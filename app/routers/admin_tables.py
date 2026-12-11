from asyncio import Lock
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import AfterValidator, AliasChoices, BaseModel, Field, StringConstraints, model_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.admin_auth import require_role
from app.db.mongo import col_staff, col_tables
from app.db.tables import (
    ADMIN_FIELDS, TableNameConflict, check_legacy_name, indexed_tables, insert_table,
    is_code_conflict, place_table, rotate_qr_token,
)
from app.services.tables import ZONE_ALIASES, canonical_zone, code_key, normalize_code, range_codes, split_codes, table_name_key

router = APIRouter(
    prefix="/api/admin/tables", tags=["admin-tables"], dependencies=[Depends(require_role("admin"))]
)

Code = Annotated[str, AfterValidator(normalize_code)]
Zone = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
SelectedZone = Annotated[Zone, AfterValidator(canonical_zone)]
Name = Annotated[str, StringConstraints(strip_whitespace=True)]
SortOrder = Annotated[int, Field(strict=True, ge=-(2**63), lt=2**63)]
Position = Annotated[int, Field(strict=True, ge=1, lt=2**63)]
placement_lock = Lock()


class TableCreateIn(BaseModel):
    zone: SelectedZone
    code: Code
    name: Name | None = None
    sortOrder: SortOrder = 0
    position: Position | None = None


class TablePatchIn(BaseModel):
    zone: SelectedZone | None = None
    code: Code | None = None
    name: Name | None = None
    sortOrder: SortOrder | None = None
    position: Position | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def reject_null_fields(self):
        for field in self.model_fields_set - {"name", "position"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} no puede ser nulo.")
        return self


class TableBulkIn(BaseModel):
    zone: SelectedZone
    prefix: str = Field(validation_alias=AliasChoices("prefix", "prefijo"))
    start: int = Field(strict=True, validation_alias=AliasChoices("start", "desde"))
    end: int = Field(strict=True, validation_alias=AliasChoices("end", "hasta"))


class ZonePatchIn(BaseModel):
    zone: Zone
    newZone: Zone


def table_or_404(doc):
    if doc is None:
        raise HTTPException(status_code=404, detail="Mesa no encontrada.")
    return doc


def table_conflict(error):
    if isinstance(error, TableNameConflict) or "nameKey" in (error.details or {}).get("keyPattern", {}):
        return HTTPException(409, detail={"field": "name", "message": "Ese nombre ya pertenece a otra mesa."})
    if is_code_conflict(error):
        return HTTPException(409, detail="Ese código ya pertenece a una mesa activa.")
    return None


@router.get("")
async def list_tables():
    return await col_tables().find({}, ADMIN_FIELDS).sort(
        [("zone", 1), ("sortOrder", 1), ("codeKey", 1), ("id", 1)]
    ).to_list(length=None)


@router.post("", status_code=201)
async def add_table(payload: TableCreateIn):
    tables = await indexed_tables()
    try:
        async with placement_lock:
            doc = await insert_table(
                tables, zone=payload.zone, code=payload.code,
                name=payload.name or None, sort_order=payload.sortOrder,
            )
            return await place_table(tables, doc, payload.position) if payload.position else doc
    except (DuplicateKeyError, TableNameConflict) as error:
        if conflict := table_conflict(error):
            raise conflict from error
        raise


@router.post("/bulk", status_code=201)
async def add_table_range(payload: TableBulkIn):
    try:
        codes = range_codes(payload.prefix, payload.start, payload.end)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    tables = await indexed_tables()
    keys = [code_key(code) for code in codes]
    existing = await tables.find(
        {"active": True, "codeKey": {"$in": keys}}, {"_id": 0, "codeKey": 1}
    ).to_list(length=len(keys))
    available, skipped = split_codes(codes, {doc["codeKey"] for doc in existing})
    order_by_code = {code: number for number, code in enumerate(codes, start=payload.start)}
    created = []
    for code in available:
        try:
            created.append(await insert_table(
                tables, zone=payload.zone, code=code, name=None, sort_order=order_by_code[code],
            ))
        except DuplicateKeyError as error:
            if not is_code_conflict(error):
                raise
            skipped.append(code)
    return {"created": created, "skipped": sorted(skipped, key=order_by_code.__getitem__)}


@router.patch("/zone")
async def rename_zone(payload: ZonePatchIn):
    result = await col_tables().update_many(
        {"zone": payload.zone},
        {"$set": {"zone": payload.newZone, "updatedAt": datetime.now(timezone.utc)}},
    )
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Zona no encontrada.")
    old_zone = canonical_zone(payload.zone)
    new_zone = canonical_zone(payload.newZone)
    if old_zone != new_zone and old_zone not in ZONE_ALIASES:
        await col_staff().update_many(
            {"assignedZones": old_zone},
            [{"$set": {"assignedZones": {"$setUnion": [{"$map": {
                "input": "$assignedZones", "as": "zone",
                "in": {"$cond": [{"$eq": ["$$zone", {"$literal": old_zone}]}, {"$literal": new_zone}, "$$zone"]},
            }}, []]}}}],
        )
    return {"updated": result.matched_count}


@router.patch("/{table_id}")
async def update_table(table_id: str, payload: TablePatchIn):
    changes = payload.model_dump(exclude_unset=True)
    position = changes.pop("position", None)
    query = {"id": table_id}
    if not changes and not position:
        return table_or_404(await col_tables().find_one(query, ADMIN_FIELDS))
    if "code" in changes:
        changes["codeKey"] = code_key(changes["code"])
    if "name" in changes:
        changes["name"] = changes["name"] or None
        changes["nameKey"] = table_name_key(changes["name"])
    changes["updatedAt"] = datetime.now(timezone.utc)
    tables = await indexed_tables()
    try:
        async with placement_lock:
            if "nameKey" in changes:
                await check_legacy_name(tables, changes["nameKey"], exclude=table_id)
            doc = table_or_404(await tables.find_one_and_update(
                query, {"$set": changes}, projection=ADMIN_FIELDS, return_document=ReturnDocument.AFTER,
            ))
            return await place_table(tables, doc, position) if position else doc
    except (DuplicateKeyError, TableNameConflict) as error:
        if conflict := table_conflict(error):
            raise conflict from error
        raise


@router.post("/{table_id}/regenerate-qr")
async def regenerate_qr(table_id: str):
    return table_or_404(await rotate_qr_token(await indexed_tables(), table_id))


@router.delete("/{table_id}")
async def deactivate_table(table_id: str):
    doc = await col_tables().find_one_and_update(
        {"id": table_id},
        {"$set": {"active": False, "updatedAt": datetime.now(timezone.utc)}},
        projection=ADMIN_FIELDS,
        return_document=ReturnDocument.AFTER,
    )
    return table_or_404(doc)
