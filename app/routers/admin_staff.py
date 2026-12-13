import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import UUID4, BaseModel, Field, StringConstraints
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.admin_auth import (
    ORDER_ROLES,
    PIN_PATTERN,
    Role,
    authenticate_password,
    authenticate_pin,
    create_session,
    hash_pin,
    pin_key,
    require_role,
    revoke_session,
)
from app.db.mongo import col_staff, col_tables
from app.services.staff_push import subscriptions as push_subscriptions
from app.services.tables import ZONE_ALIASES, distinct_zones

router = APIRouter(prefix="/api/admin", tags=["admin-staff"])
admin_only = Depends(require_role("admin"))
staff_fields = {"_id": 0, "id": 1, "name": 1, "role": 1, "active": 1, "createdAt": 1, "assignedZones": 1}
ATTEMPT_WINDOW = 600


@dataclass
class LoginWindow:
    last_used: float
    failures: deque[float] = field(default_factory=deque)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


login_windows: dict[str, LoginWindow] = {}
last_prune = 0.0

Pin = Annotated[str, StringConstraints(pattern=PIN_PATTERN)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ZoneName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class LoginIn(BaseModel):
    password: str | None = None
    pin: str | None = None


class StaffCreateIn(BaseModel):
    name: Name
    role: Role = "mozo"
    pin: Pin
    active: bool = True
    assignedZones: list[ZoneName] = Field(default_factory=list, max_length=100)


class StaffPatchIn(BaseModel):
    name: Name | None = None
    role: Role | None = None
    active: bool | None = None
    pin: Pin | None = None
    assignedZones: list[ZoneName] | None = Field(default=None, max_length=100)


def login_window(ip: str) -> LoginWindow:
    global last_prune
    now = time.monotonic()
    if now - last_prune >= ATTEMPT_WINDOW:
        for address, window in list(login_windows.items()):
            if window.last_used <= now - ATTEMPT_WINDOW and not window.lock.locked():
                del login_windows[address]
        last_prune = now

    if ip not in login_windows:
        login_windows[ip] = LoginWindow(last_used=now)
    window = login_windows[ip]
    window.last_used = now
    return window


@router.post("/login")
async def admin_login(payload: LoginIn, request: Request):
    ip = request.client.host if request.client else "unknown"
    window = login_window(ip)
    async with window.lock:
        window.last_used = time.monotonic()
        cutoff = window.last_used - ATTEMPT_WINDOW
        while window.failures and window.failures[0] <= cutoff:
            window.failures.popleft()
        if len(window.failures) >= 5:
            raise HTTPException(
                status_code=429,
                detail="Demasiados intentos. Vuelve a intentarlo en unos minutos.",
            )

        staff = None
        if payload.password is not None and payload.pin is None:
            staff = authenticate_password(payload.password)
        elif payload.pin is not None and payload.password is None:
            staff = await authenticate_pin(payload.pin)
        if not staff:
            window.failures.append(time.monotonic())
            raise HTTPException(status_code=401, detail="Credenciales incorrectas.")

    token = await create_session(staff)
    return {"ok": True, "token": token, "role": staff["role"], "name": staff["name"]}


@router.post("/logout")
async def admin_logout(
    pushInstallation: UUID4 | None = None,
    session: dict = Depends(require_role(*ORDER_ROLES)),
):
    if pushInstallation and session["role"] == "mozo":
        await push_subscriptions().delete_one({"_id": str(pushInstallation), "staffId": session["staffId"]})
    await revoke_session(session)
    return {"ok": True}


async def staff_collection():
    staff = col_staff()
    await staff.create_index("pinKey", unique=True, partialFilterExpression={"active": True})
    return staff


async def available_zones():
    return distinct_zones([*ZONE_ALIASES, *await col_tables().distinct("zone")])


async def checked_zones(zones):
    zones = distinct_zones(zones)
    if zones and set(zones) - set(await available_zones()):
        raise HTTPException(status_code=422, detail="Elige zonas registradas en Mesas y QR.")
    return zones


def staff_view(doc):
    return {**doc, "assignedZones": distinct_zones(doc.get("assignedZones") or []) if doc["role"] == "mozo" else []}


@router.get("/staff", dependencies=[admin_only])
async def list_staff():
    return [staff_view(doc) async for doc in col_staff().find({}, staff_fields).sort("createdAt", 1)]


@router.get("/staff/zones", dependencies=[admin_only])
async def list_staff_zones():
    return await available_zones()


@router.post("/staff", status_code=201, dependencies=[admin_only])
async def add_staff(payload: StaffCreateIn):
    staff = await staff_collection()
    doc = {
        **payload.model_dump(exclude={"pin"}),
        "assignedZones": await checked_zones(payload.assignedZones) if payload.role == "mozo" else [],
        "id": uuid4().hex,
        "createdAt": int(time.time()),
        "authVersion": uuid4().hex,
        "pinKey": pin_key(payload.pin),
        "pinHash": await asyncio.to_thread(hash_pin, payload.pin),
    }
    try:
        await staff.insert_one(doc)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail="Ese PIN ya pertenece a personal activo.") from exc
    return staff_view({field: doc[field] for field, include in staff_fields.items() if include})


@router.patch("/staff/{staff_id}", dependencies=[admin_only])
async def update_staff(staff_id: str, payload: StaffPatchIn):
    staff = await staff_collection()
    changes = payload.model_dump(exclude_none=True, exclude={"pin", "assignedZones"})
    query = {"id": staff_id}
    if payload.role == "admin":
        changes["assignedZones"] = []
    elif payload.assignedZones is not None:
        role = payload.role
        if role is None:
            current = await staff.find_one(query, {"role": 1})
            if not current:
                raise HTTPException(status_code=404, detail="Persona no encontrada.")
            role = current["role"]
            query["role"] = role
        changes["assignedZones"] = await checked_zones(payload.assignedZones) if role == "mozo" else []
    if payload.pin is not None:
        changes["pinKey"] = pin_key(payload.pin)
        changes["pinHash"] = await asyncio.to_thread(hash_pin, payload.pin)
    if changes.keys() & {"pinHash", "role", "active"}:
        changes["authVersion"] = uuid4().hex

    try:
        if changes:
            doc = await staff.find_one_and_update(
                query, {"$set": changes}, projection=staff_fields, return_document=ReturnDocument.AFTER
            )
        else:
            doc = await staff.find_one(query, staff_fields)
    except DuplicateKeyError as exc:
        raise HTTPException(status_code=409, detail="Ese PIN ya pertenece a personal activo.") from exc
    if not doc:
        if "role" in query and await staff.find_one({"id": staff_id}, {"_id": 1}):
            raise HTTPException(status_code=409, detail="El rol cambió. Recarga la lista de personal y vuelve a intentarlo.")
        raise HTTPException(status_code=404, detail="Persona no encontrada.")
    return staff_view(doc)


@router.delete("/staff/{staff_id}", status_code=204)
async def delete_staff(staff_id: str, session: dict = admin_only):
    if session["staffId"] == staff_id:
        raise HTTPException(status_code=409, detail="No puedes eliminar la cuenta con la que iniciaste sesión.")

    result = await col_staff().delete_one({"id": staff_id})
    if not result.deleted_count:
        raise HTTPException(status_code=404, detail="Persona no encontrada.")
