from datetime import date
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from pymongo import ReturnDocument
from typing import Dict, List, Optional, Literal
import time

from app.core.admin_auth import require_role
from app.db.mongo import col_menus, col_items, col_extras
from app.schemas.catalog import ClockTime, MenuServiceHours, MenuTimePrice, MenuType
from app.services.catalog_service import today_str_lima
from app.services.delivery_availability import delivery_enabled, set_delivery_enabled
from app.services.dish_image_store import mark_image_used
from app.services.menu_hours import DEFAULT_SERVICE_HOURS

router = APIRouter(prefix="/api/admin", tags=["admin-catalog"], dependencies=[Depends(require_role("admin"))])

class AddToMenuIn(BaseModel):
    course: Literal["entrada", "fondo", "bebida"]
    itemId: str
    menuId: Optional[str] = None

class UpsertItemIn(BaseModel):
    id: str
    name: str
    price: float
    category: str
    menuType: MenuType
    imageUrl: Optional[str] = ""
    description: Optional[str] = ""
    allowedExtras: List[str] = Field(default_factory=list)
    tableUnitPrice: float | None = Field(default=None, gt=0, allow_inf_nan=False)

    # ✅ para bebidas del menú (recargo)
    surcharge: float = 0
    freeAtTable: bool | None = None

class UpsertExtraIn(BaseModel):
    id: str
    name: str
    price: float
    imageUrl: Optional[str] = ""
    description: Optional[str] = ""
    isGlobal: bool = True
    isActive: bool = True  # ✅ baja “definitiva” si False
    freeAtTable: bool | None = None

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
    visibleFrom: ClockTime | None = None
    serviceHours: MenuServiceHours | None = None
    deliveryFee: float = 5.0 # ✅ NUEVO CAMPO QUE LLEGA DESDE EL FRONTEND
    promoNote: str | None = None
    timePrices: dict[Literal["mesa", "pickup"], MenuTimePrice] | None = None

class SetMenuActiveIn(BaseModel):
    id: str
    isActive: bool = False

async def save_catalog_item(payload: UpsertItemIn, *, insert_id=None, session=None):
    now = int(time.time())
    doc = payload.model_dump()
    if "tableUnitPrice" not in payload.model_fields_set:
        doc.pop("tableUnitPrice", None)
    await mark_image_used(doc["imageUrl"], session)

    initial = {"createdAt": now, "stats": {"numRequests": 0}}
    if insert_id is not None:
        image_url = doc.get("imageUrl")
        update = {"$setOnInsert": {**doc, **initial}}
        if image_url:
            del update["$setOnInsert"]["imageUrl"]
            update["$set"] = {"imageUrl": image_url}
        await col_items().update_one(
            {"_id": insert_id}, update, upsert=True, session=session,
        )
    else:
        await col_items().update_one(
            {"id": doc["id"]}, {"$set": doc, "$setOnInsert": initial}, upsert=True, session=session,
        )


async def save_catalog_photo(item_id, image_url, session=None):
    await mark_image_used(image_url, session)
    await col_items().update_one({"id": item_id}, {"$set": {"imageUrl": image_url}}, session=session)


@router.post("/items/upsert")
async def upsert_item(payload: UpsertItemIn):
    await save_catalog_item(payload)
    return {"ok": True, "id": payload.id}

@router.get("/extras")
async def list_admin_extras():
    return await col_extras().find({}, {"_id": 0}).to_list(length=2000)


@router.post("/extras/upsert")
async def upsert_extra(payload: UpsertExtraIn):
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

async def save_catalog_menu(payload: PublishMenuIn, *, database_id=None, session=None):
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
    if payload.promoNote is not None:
        doc["promoNote"] = payload.promoNote
    if payload.timePrices is not None:
        doc["timePrices"] = {method: rule.model_dump() for method, rule in payload.timePrices.items()}
    if "visibleFrom" in payload.model_fields_set:
        doc["visibleFrom"] = payload.visibleFrom
    initial = {"createdAt": now, "stats": {"numOrders": 0}}
    if payload.serviceHours is not None:
        doc["serviceHours"] = payload.serviceHours.model_dump(by_alias=True)
    elif "visibleFrom" not in payload.model_fields_set:
        initial["serviceHours"] = DEFAULT_SERVICE_HOURS

    return await col_menus().find_one_and_update(
        {"id": menu_id} if database_id is None else {"_id": database_id},
        {
            "$set": doc,
            "$setOnInsert": initial,
        },
        upsert=True,
        projection={"_id": 0},
        return_document=ReturnDocument.AFTER,
        session=session,
    )


@router.get("/menus/planning")
async def list_planning_menus():
    return await col_menus().find({}, {"_id": 0}).sort([("date", -1), ("createdAt", -1), ("id", 1)]).to_list(length=1000)


class DeliveryAvailabilityIn(BaseModel):
    enabled: StrictBool


@router.get("/delivery-availability/{day}")
async def get_delivery_availability(day: date):
    return {"date": day.isoformat(), "enabled": await delivery_enabled(day.isoformat())}


@router.patch("/delivery-availability/{day}")
async def update_delivery_availability(day: date, payload: DeliveryAvailabilityIn):
    await set_delivery_enabled(day.isoformat(), payload.enabled)
    return {"date": day.isoformat(), "enabled": payload.enabled}


@router.post("/menus/publish")
async def publish_menu(payload: PublishMenuIn):
    menu = await save_catalog_menu(payload)
    return {"ok": True, "activeMenuId": menu["id"], "date": menu["date"]}

class SetExtraAvailabilityIn(BaseModel):
    id: str
    date: Optional[str] = None   # si no mandas, usa hoy Lima
    available: bool = True       # True=habilitar, False=deshabilitar

@router.post("/extras/availability")
async def set_extra_availability(payload: SetExtraAvailabilityIn):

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
async def set_menu_active(payload: SetMenuActiveIn):
    now = int(time.time())
    await col_menus().update_one(
        {"id": payload.id},
        {"$set": {"isActive": payload.isActive, "updatedAt": now}}
    )
    return {"ok": True, "id": payload.id, "isActive": payload.isActive}

@router.post("/menus/add-item")
async def add_item_to_menu(payload: AddToMenuIn):

    # Si no mandan menuId, usamos el menú activo
    query = {"id": payload.menuId} if payload.menuId else {"isActive": True}

    # Agrega sin duplicar
    field = f"courses.{payload.course}"
    result = await col_menus().update_one(query, {"$addToSet": {field: payload.itemId}})

    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Active menu not found (or menuId not found)")

    return {"ok": True, "course": payload.course, "itemId": payload.itemId}
