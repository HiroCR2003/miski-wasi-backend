from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import UUID4, BaseModel, Field, field_validator

from app.core.admin_auth import require_role
from app.core.config import settings
from app.services.staff_push import configured, deliver, subscriptions, valid_endpoint, valid_key

router = APIRouter(prefix="/api/staff/push", tags=["staff-push"])
mozo_only = Depends(require_role("mozo"))


class PushKeys(BaseModel):
    p256dh: str = Field(pattern=r"^[A-Za-z0-9_-]{87}=?$")
    auth: str = Field(pattern=r"^[A-Za-z0-9_-]{22}={0,2}$")

    @field_validator("p256dh", "auth")
    @classmethod
    def check_key(cls, value, info):
        if not valid_key(value, 65 if info.field_name == "p256dh" else 16):
            raise ValueError("Clave de suscripción inválida.")
        return value


class PushSubscription(BaseModel):
    endpoint: str = Field(max_length=2048)
    keys: PushKeys

    @field_validator("endpoint")
    @classmethod
    def check_endpoint(cls, value):
        if not valid_endpoint(value):
            raise ValueError("Proveedor de notificaciones no compatible.")
        return value


def owner(installation: UUID4, session):
    return {"_id": str(installation), "staffId": session["staffId"], "authVersion": session.get("authVersion")}


@router.get("/{installation}")
async def push_status(installation: UUID4, response: Response, session: dict = mozo_only):
    response.headers["Cache-Control"] = "no-store"
    if not configured():
        return {"publicKey": None, "active": False}
    row = await subscriptions().find_one(owner(installation, session), {"_id": 1})
    return {"publicKey": settings.WEB_PUSH_PUBLIC_KEY, "active": row is not None}


@router.put("/{installation}", status_code=204)
async def save_subscription(installation: UUID4, body: PushSubscription, session: dict = mozo_only):
    if not configured():
        raise HTTPException(503, "Las notificaciones todavía no están configuradas.")
    fields = owner(installation, session)
    key = fields.pop("_id")
    await subscriptions().update_one(
        {"_id": key}, {"$set": {
            **fields, "subscription": body.model_dump(), "updatedAt": datetime.now(timezone.utc),
        }},
        upsert=True,
    )
    return Response(status_code=204)


@router.delete("/{installation}", status_code=204)
async def remove_subscription(installation: UUID4, session: dict = mozo_only):
    await subscriptions().delete_one(owner(installation, session))
    return Response(status_code=204)


@router.post("/{installation}/test", status_code=204)
async def test_subscription(installation: UUID4, session: dict = mozo_only):
    if not configured():
        raise HTTPException(503, "Las notificaciones todavía no están configuradas.")
    row = await subscriptions().find_one(owner(installation, session))
    if not row:
        raise HTTPException(404, "Activa las notificaciones en este dispositivo.")
    if not await deliver(row, {"title": "Miski Wasi", "body": "Este celular recibe avisos de pedidos.", "tag": "test"}):
        raise HTTPException(502, "No pudimos enviar la prueba. Intenta activar las notificaciones de nuevo.")
    return Response(status_code=204)
