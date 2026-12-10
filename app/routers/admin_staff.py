import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import UUID4, BaseModel, StringConstraints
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
from app.db.mongo import col_staff
from app.services.staff_push import subscriptions as push_subscriptions

router = APIRouter(prefix="/api/admin", tags=["admin-staff"])
admin_only = Depends(require_role("admin"))
staff_fields = {"_id": 0, "id": 1, "name": 1, "role": 1, "active": 1, "createdAt": 1}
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


class LoginIn(BaseModel):
    password: str | None = None
    pin: str | None = None


class StaffCreateIn(BaseModel):
    name: Name
    role: Role = "mozo"
    pin: Pin
    active: bool = True


class StaffPatchIn(BaseModel):
    name: Name | None = None
    role: Role | None = None
    active: bool | None = None
    pin: Pin | None = None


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


@router.get("/staff", dependencies=[admin_only])
async def list_staff():
    return await col_staff().find({}, staff_fields).sort("createdAt", 1).to_list(length=None)


@router.post("/staff", status_code=201, dependencies=[admin_only])
async def add_staff(payload: StaffCreateIn):
    staff = await staff_collection()
    doc = {
        **payload.model_dump(exclude={"pin"}),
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
    return {field: doc[field] for field, include in staff_fields.items() if include}


@router.patch("/staff/{staff_id}", dependencies=[admin_only])
async def update_staff(staff_id: str, payload: StaffPatchIn):
    staff = await staff_collection()
    changes = payload.model_dump(exclude_none=True, exclude={"pin"})
    if payload.pin is not None:
        changes["pinKey"] = pin_key(payload.pin)
        changes["pinHash"] = await asyncio.to_thread(hash_pin, payload.pin)
    if changes.keys() & {"pinHash", "role", "active"}:
        changes["authVersion"] = uuid4().hex

    query = {"id": staff_id}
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
        raise HTTPException(status_code=404, detail="Persona no encontrada.")
    return doc
