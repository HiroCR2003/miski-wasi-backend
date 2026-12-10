from datetime import datetime, timezone
from secrets import token_urlsafe
from uuid import uuid4

from pymongo import ReturnDocument, UpdateOne
from pymongo.errors import DuplicateKeyError

from app.db.mongo import col_tables
from app.services.tables import canonical_zone, code_key, order_in_zone, table_name_key

ADMIN_FIELDS = {"_id": 0, "codeKey": 0, "nameKey": 0}


class TableNameConflict(ValueError):
    pass


def is_code_conflict(error: DuplicateKeyError) -> bool:
    return "codeKey" in (error.details or {}).get("keyPattern", {})


async def indexed_tables():
    tables = col_tables()
    await tables.create_index("codeKey", unique=True, partialFilterExpression={"active": True})
    await tables.create_index("id", unique=True)
    await tables.create_index("qrToken", unique=True)
    await tables.create_index("nameKey", unique=True, partialFilterExpression={"nameKey": {"$type": "string"}})
    return tables


async def check_legacy_name(tables, key, exclude=None):
    if not key:
        return
    async for table in tables.find(
        {"id": {"$ne": exclude}, "name": {"$type": "string"}, "nameKey": {"$exists": False}},
        {"_id": 0, "name": 1},
    ):
        if table_name_key(table["name"]) == key:
            raise TableNameConflict


async def place_table(tables, table, position):
    zone = canonical_zone(table["zone"])
    rows = tables.find({"id": {"$ne": table["id"]}}, {"_id": 0, "id": 1, "code": 1, "zone": 1, "sortOrder": 1})
    ordered = sorted([row async for row in rows if canonical_zone(row["zone"]) == zone], key=order_in_zone)
    index = min(position, len(ordered) + 1)
    ordered.insert(index - 1, table)
    if updates := [
        UpdateOne({"id": row["id"], "zone": row["zone"]}, {"$set": {"zone": zone, "sortOrder": index}})
        for index, row in enumerate(ordered, start=1)
        if index != row.get("sortOrder") or zone != row["zone"]
    ]:
        await tables.bulk_write(updates, ordered=False)
    return {**table, "zone": zone, "sortOrder": index}


async def insert_table(tables, *, zone: str, code: str, name: str | None, sort_order: int):
    now = datetime.now(timezone.utc)
    name_key = table_name_key(name)
    await check_legacy_name(tables, name_key)
    doc = {
        "id": str(uuid4()),
        "zone": zone,
        "code": code,
        "codeKey": code_key(code),
        "name": name,
        "sortOrder": sort_order,
        "active": True,
        "qrTokenUpdatedAt": now,
        "createdAt": now,
        "updatedAt": now,
    }
    if name_key:
        doc["nameKey"] = name_key
    for attempt in range(3):
        doc["qrToken"] = token_urlsafe(16)
        try:
            await tables.insert_one(doc.copy())
        except DuplicateKeyError as error:
            if attempt == 2 or "qrToken" not in (error.details or {}).get("keyPattern", {}):
                raise
        else:
            return {key: value for key, value in doc.items() if key not in ADMIN_FIELDS}


async def rotate_qr_token(tables, table_id: str):
    for attempt in range(3):
        token = token_urlsafe(16)
        now = datetime.now(timezone.utc)
        try:
            doc = await tables.find_one_and_update(
                {"id": table_id, "qrToken": {"$ne": token}},
                {"$set": {"qrToken": token, "qrTokenUpdatedAt": now, "updatedAt": now}},
                projection=ADMIN_FIELDS,
                return_document=ReturnDocument.AFTER,
            )
        except DuplicateKeyError as error:
            if attempt == 2 or "qrToken" not in (error.details or {}).get("keyPattern", {}):
                raise
            continue
        if doc is not None:
            return doc
        if not await tables.find_one({"id": table_id}, {"_id": 1}):
            return None
    raise RuntimeError("No se pudo generar un token QR diferente.")
