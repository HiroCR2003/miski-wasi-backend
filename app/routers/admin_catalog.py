from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field
from typing import Dict, List, Optional, Literal
import time
from zoneinfo import ZoneInfo
from datetime import datetime

from app.core.config import settings
from app.db.mongo import col_menus, col_items, col_extras

router = APIRouter(prefix="/api/admin", tags=["admin-catalog"])

def require_admin(x_admin_token: Optional[str]) -> None:
    if not settings.ADMIN_TOKEN or x_admin_token != settings.ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")

def today_str_lima() -> str:
    """
    Devuelve YYYY-MM-DD en zona Lima.
    En Windows puede fallar ZoneInfo si no está tzdata, por eso hay fallback.
    """
    try:
        return datetime.now(ZoneInfo("America/Lima")).date().isoformat()
    except Exception:
        return datetime.now().date().isoformat()
    
class AddToMenuIn(BaseModel):
    course: Literal["entrada", "fondo", "bebida"]
    itemId: str
    menuId: Optional[str] = None

class UpsertItemIn(BaseModel):
    id: str
    name: str
    price: float
    category: str
    menuType: str
    imageUrl: Optional[str] = ""
    description: Optional[str] = ""
    allowedExtras: List[str] = Field(default_factory=list)

    # ✅ para bebidas del menú (recargo)
    surcharge: float = 0

class UpsertExtraIn(BaseModel):
    id: str
    name: str
    price: float
    imageUrl: Optional[str] = ""
    description: Optional[str] = ""
    isGlobal: bool = True
    isActive: bool = True  # ✅ baja “definitiva” si False

class PublishMenuIn(BaseModel):
    # si no mandas date, usa hoy (Lima)
    date: Optional[str] = None  # "YYYY-MM-DD"
    id: Optional[str] = None
    name: str = "Menú del día"
    price: float
    courses: Dict[str, List[str]] = Field(default_factory=dict)  
    carta: List[str] = Field(default_factory=list) 
    extras: List[str] = Field(default_factory=list) 
    isActive: bool = True 
    deliveryFee: float = 5.0 # ✅ NUEVO CAMPO QUE LLEGA DESDE EL FRONTEND

class SetMenuActiveIn(BaseModel):
    id: str
    isActive: bool = False

class LoginIn(BaseModel):
    password: str

def require_admin(x_admin_token: Optional[str]) -> None:
    if not settings.ADMIN_TOKEN or x_admin_token != settings.ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")

# ✅ AÑADE ESTA NUEVA RUTA PARA EL LOGIN
@router.post("/login")
async def admin_login(payload: LoginIn):
    # Comparamos la clave enviada (payload.password) con el token seguro de tu .env
    if not settings.ADMIN_TOKEN or payload.password != settings.ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Credenciales incorrectas")
    
    # Si la clave es correcta, devolvemos el token para que el frontend lo guarde
    return {"ok": True, "token": settings.ADMIN_TOKEN}

@router.post("/items/upsert")
async def upsert_item(payload: UpsertItemIn, x_admin_token: Optional[str] = Header(default=None)):
    require_admin(x_admin_token)
    now = int(time.time())
    doc = payload.model_dump()

    await col_items().update_one(
        {"id": doc["id"]},
        {
            "$set": doc,
            # ✅ stats SOLO al crear por primera vez
            "$setOnInsert": {"createdAt": now, "stats": {"numRequests": 0}},
        },
        upsert=True,
    )
    return {"ok": True, "id": doc["id"]}

@router.post("/extras/upsert")
async def upsert_extra(payload: UpsertExtraIn, x_admin_token: Optional[str] = Header(default=None)):
    require_admin(x_admin_token)
    now = int(time.time())
    doc = payload.model_dump()

    await col_extras().update_one(
        {"id": doc["id"]},
        {
            "$set": doc,
            "$setOnInsert": {"createdAt": now, "stats": {"numRequests": 0}},
        },
        upsert=True,
    )
    return {"ok": True, "id": doc["id"]}

@router.post("/menus/publish")
async def publish_menu(payload: PublishMenuIn, x_admin_token: Optional[str] = Header(default=None)):
    require_admin(x_admin_token)

    today_str = today_str_lima()
    
    date_str = payload.date or today_str
    menu_id = payload.id or f"menu_{date_str}"

    now = int(time.time())

    # ❌ ELIMINADO: Ya no desactivamos todos los menús anteriores.
    # Así permitimos que hayan menús programados para mañana y sigan activos.

    doc = {
        "id": menu_id,
        "name": payload.name,
        "date": date_str,
        "price": payload.price,
        "deliveryFee": payload.deliveryFee, # ✅ GUARDAR EL COSTO DE DELIVERY DEL DÍA
        "isActive": payload.isActive, 
        "updatedAt": now,
        "courses": payload.courses,
        "carta": payload.carta,   
        "extras": payload.extras, 
    }

    await col_menus().update_one(
        {"id": menu_id},
        {
            "$set": doc,
            "$setOnInsert": {"createdAt": now, "stats": {"numOrders": 0}},
        },
        upsert=True,
    )

    return {"ok": True, "activeMenuId": menu_id, "date": date_str}

class SetExtraAvailabilityIn(BaseModel):
    id: str
    date: Optional[str] = None   # si no mandas, usa hoy Lima
    available: bool = True       # True=habilitar, False=deshabilitar

@router.post("/extras/availability")
async def set_extra_availability(payload: SetExtraAvailabilityIn, x_admin_token: Optional[str] = Header(default=None)):
    require_admin(x_admin_token)

    today_str = today_str_lima()
    date_str = payload.date or today_str

    if payload.available:
        # habilitar: quitar fecha de disabledDates
        await col_extras().update_one(
            {"id": payload.id},
            {"$pull": {"disabledDates": date_str}}
        )
    else:
        # deshabilitar: agregar fecha a disabledDates
        await col_extras().update_one(
            {"id": payload.id},
            {"$addToSet": {"disabledDates": date_str}}
        )

    return {"ok": True, "id": payload.id, "date": date_str, "available": payload.available}

@router.post("/menus/active")
async def set_menu_active(payload: SetMenuActiveIn, x_admin_token: Optional[str] = Header(default=None)):
    require_admin(x_admin_token)
    now = int(time.time())
    await col_menus().update_one(
        {"id": payload.id},
        {"$set": {"isActive": payload.isActive, "updatedAt": now}}
    )
    return {"ok": True, "id": payload.id, "isActive": payload.isActive}

@router.post("/menus/add-item")
async def add_item_to_menu(payload: AddToMenuIn, x_admin_token: Optional[str] = Header(default=None)):
    require_admin(x_admin_token)

    # Si no mandan menuId, usamos el menú activo
    query = {"id": payload.menuId} if payload.menuId else {"isActive": True}

    # Agrega sin duplicar
    field = f"courses.{payload.course}"
    result = await col_menus().update_one(query, {"$addToSet": {field: payload.itemId}})

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Active menu not found (or menuId not found)")

    return {"ok": True, "course": payload.course, "itemId": payload.itemId}