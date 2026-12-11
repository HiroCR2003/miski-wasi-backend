import asyncio
import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import Header, HTTPException

from app.core.config import settings
from app.db.mongo import col_sessions, col_staff
from app.services.tables import distinct_zones

Role = Literal["admin", "mozo"]
ORDER_ROLES = ("admin", "mozo")
BOOTSTRAP_STAFF_ID = "env-admin"
PIN_PATTERN = r"^[0-9]{4,6}$"
PIN_ITERATIONS = 600_000


def _derive_pin(pin: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, iterations)


def hash_pin(pin: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _derive_pin(pin, salt, PIN_ITERATIONS)
    return f"{PIN_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin(pin: str, encoded: str) -> bool:
    iterations, salt, digest = encoded.split("$")
    candidate = _derive_pin(pin, bytes.fromhex(salt), int(iterations))
    return hmac.compare_digest(candidate, bytes.fromhex(digest))


def pin_key(pin: str) -> str:
    # The unique partial index serializes PIN claims across API workers.
    secret = settings.STAFF_PIN_KEY or settings.ADMIN_TOKEN
    return hmac.digest(secret.encode(), f"staff-pin:{pin}".encode(), "sha256").hex()


def authenticate_password(password: str):
    if settings.ADMIN_TOKEN and hmac.compare_digest(password.encode(), settings.ADMIN_TOKEN.encode()):
        return {"id": BOOTSTRAP_STAFF_ID, "role": "admin", "name": "Administrador"}
    return None


async def authenticate_pin(pin: str):
    if not re.fullmatch(PIN_PATTERN, pin):
        return None
    staff = await col_staff().find_one({"pinKey": pin_key(pin), "active": True})
    if staff and await asyncio.to_thread(verify_pin, pin, staff["pinHash"]):
        return staff
    return None


def _session_key(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session(staff: dict) -> str:
    token = secrets.token_urlsafe(32)
    sessions = col_sessions()
    await sessions.create_index("expiresAt", expireAfterSeconds=0)
    await sessions.insert_one({
        "_id": _session_key(token),
        "staffId": staff["id"],
        "role": staff["role"],
        "authVersion": staff.get("authVersion"),
        "expiresAt": datetime.now(timezone.utc) + timedelta(hours=12),
    })
    return token


async def get_session(token: str | None):
    if not token or len(token) != 43:
        return None
    session = await col_sessions().find_one({
        "_id": _session_key(token),
        "expiresAt": {"$gt": datetime.now(timezone.utc)},
    })
    if not session or session["staffId"] == BOOTSTRAP_STAFF_ID:
        return session

    staff = await col_staff().find_one({
        "id": session["staffId"],
        "active": True,
        "role": session["role"],
        "authVersion": session["authVersion"],
    }, {"_id": 0, "name": 1, "assignedZones": 1})
    if not staff:
        return None
    zones = distinct_zones(staff.get("assignedZones") or []) if session["role"] == "mozo" else []
    return {**session, "name": staff["name"], "assignedZones": zones}


def staff_actor(session):
    return {"staffId": session["staffId"], "name": session.get("name", "Administrador")}


async def revoke_session(session: dict):
    await col_sessions().delete_one({"_id": session["_id"]})


def require_role(*roles: Role):
    async def check_role(x_admin_token: str | None = Header(default=None)):
        session = await get_session(x_admin_token)
        if not session:
            raise HTTPException(status_code=401, detail="Sesión inválida o vencida.")
        if session["role"] not in roles:
            raise HTTPException(status_code=403, detail="Permisos insuficientes.")
        return session
    return check_role
