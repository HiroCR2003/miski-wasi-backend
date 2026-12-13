from datetime import date
from decimal import Decimal
from math import isfinite
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool, model_validator
from pymongo import ReturnDocument
from typing import Dict, List, Optional, Literal
import time

from app.core.admin_auth import require_role
from app.db.mongo import col_menus, col_items, col_extras
from app.schemas.catalog import ClockTime, ExtraChannel, MenuServiceHours, MenuTimePrices, MenuType
from app.services.catalog_channels import is_drink, offers_carta, offers_menu
from app.services.catalog_service import today_str_lima
from app.services.delivery_availability import (
    delivery_enabled, get_free_delivery_minimum, set_delivery_enabled, set_free_delivery_minimum,
)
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
    channel: ExtraChannel = "both"
    freeAtTable: bool | None = None

class PublishMenuIn(BaseModel):
    # si no mandas date, usa hoy (Lima)
    date: Optional[str] = None  # "YYYY-MM-DD"
    id: Optional[str] = None
    name: str = "Menú del día"
    price: float
    courses: Dict[str, List[str]] = Field(default_factory=dict)  
    defaultDrinkId: str | None = Field(default=None, min_length=1)
    carta: List[str] = Field(default_factory=list) 
    extras: List[str] = Field(default_factory=list) 
    isActive: bool = True
    visibleFrom: ClockTime | None = None
    serviceHours: MenuServiceHours | None = None
    deliveryFee: float = 5.0 # ✅ NUEVO CAMPO QUE LLEGA DESDE EL FRONTEND
    promoNote: str | None = None
    timePrices: MenuTimePrices | None = None

class SetMenuActiveIn(BaseModel):
    id: str
    isActive: bool = False
    date: str | None = None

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

@router.get("/items")
async def list_admin_items():
    return await col_items().find({}, {"_id": 0}).to_list(length=5000)


class DishPriceSelection(BaseModel):
    id: str = Field(min_length=1)
    expectedPrice: float | None = Field(gt=0, allow_inf_nan=False, strict=True)


class BulkDishPriceIn(BaseModel):
    category: Literal["entrada", "fondo", "bebida", "carta"]
    field: Literal["price", "tableUnitPrice"]
    price: float = Field(gt=0, allow_inf_nan=False, strict=True)
    items: list[DishPriceSelection] = Field(min_length=1, max_length=5000)

    @model_validator(mode="after")
    def validate_selection(self):
        if round(self.price, 2) != self.price:
            raise ValueError("Usa hasta dos decimales en el nuevo precio.")
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("La selección contiene platos repetidos.")
        return self


def _supports_bulk_price(item, payload):
    category = str(item.get("category") or "").lower()
    if payload.category == "bebida":
        belongs = is_drink(item)
    elif payload.category == "carta":
        belongs = offers_carta(item)
    else:
        belongs = category == payload.category
    if payload.field == "tableUnitPrice":
        return belongs and offers_menu(item) and not is_drink(item)
    return belongs and (offers_carta(item) or (offers_menu(item) and category in ("entrada", "fondo")))


def _effective_bulk_price(item, field):
    value = item.get(field)
    if field == "tableUnitPrice" and not value:
        value = item.get("price")
    if not isinstance(value, (int, float, str)) or isinstance(value, bool):
        return None
    try:
        amount = float(value)
    except (ValueError, OverflowError):
        return None
    return amount if isfinite(amount) and amount > 0 else None


@router.post("/items/prices")
async def change_dish_prices(payload: BulkDishPriceIn):
    collection = col_items()
    ids = [item.id for item in payload.items]
    lookup = {"id": {"$in": ids}}
    documents = await collection.find(lookup).to_list(length=len(ids) + 1)
    dishes = {dish["id"]: dish for dish in documents}
    stale = "El catálogo cambió. Revisa los precios actuales antes de confirmar."
    if len(documents) != len(ids) or dishes.keys() != set(ids):
        raise HTTPException(409, stale)

    checks = []
    unchanged = set()
    for selection in payload.items:
        dish = dishes[selection.id]
        if not _supports_bulk_price(dish, payload):
            raise HTTPException(422, "La selección incluye productos que no admiten este precio en el filtro elegido.")
        current = _effective_bulk_price(dish, payload.field)
        if current != selection.expectedPrice:
            raise HTTPException(409, stale)
        if current == payload.price:
            unchanged.add(selection.id)
            continue
        checks.append({key: dish.get(key) for key in {"_id", "id", "category", "menuType", "price", payload.field}})

    pending = [item_id for item_id in ids if item_id not in unchanged]
    if not checks:
        return {"updatedIds": [], "skippedIds": []}

    result = await collection.update_many(
        {"$or": checks}, {"$set": {payload.field: payload.price, "updatedAt": int(time.time())}}
    )
    if result.matched_count == len(pending):
        return {"updatedIds": pending, "skippedIds": []}

    # Reconcile any concurrent edits without overwriting prices changed since preview.
    current = await collection.find({"id": {"$in": pending}}).to_list(length=len(pending))
    applied = {dish["id"] for dish in current
               if _supports_bulk_price(dish, payload) and dish.get(payload.field) == payload.price}
    return {"updatedIds": [item for item in pending if item in applied],
            "skippedIds": [item for item in pending if item not in applied]}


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
    courses = payload.courses.copy()
    if drink_id := payload.defaultDrinkId:
        drink = await col_items().find_one({"id": drink_id}, session=session)
        if not drink or drink.get("isActive") is False or not is_drink(drink) or not offers_menu(drink):
            raise HTTPException(422, "Elige un refresco del día habilitado para menú.")
        courses["bebida"] = [drink_id, *(item_id for item_id in courses.get("bebida", []) if item_id != drink_id)]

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
        "courses": courses,
        "defaultDrinkId": payload.defaultDrinkId,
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


class DeliverySettingsIn(BaseModel):
    freeDeliveryMinimum: Decimal | None = Field(ge=0, max_digits=12, decimal_places=2, allow_inf_nan=False)


@router.get("/delivery-settings")
async def get_delivery_settings():
    return {"freeDeliveryMinimum": await get_free_delivery_minimum()}


@router.patch("/delivery-settings")
async def update_delivery_settings(payload: DeliverySettingsIn):
    amount = float(payload.freeDeliveryMinimum) if payload.freeDeliveryMinimum is not None else None
    await set_free_delivery_minimum(amount)
    return {"freeDeliveryMinimum": amount}


@router.post("/menus/publish")
async def publish_menu(payload: PublishMenuIn):
    menu = await save_catalog_menu(payload)
    return {"ok": True, "activeMenuId": menu["id"], "date": menu["date"]}

@router.post("/menus/active")
async def set_menu_active(payload: SetMenuActiveIn):
    query = {"id": payload.id}
    if payload.date is not None:
        if payload.date != today_str_lima():
            raise HTTPException(409, "La fecha cambió. Recarga la lista de menús e inténtalo de nuevo.")
        query["date"] = payload.date

    result = await col_menus().update_one(
        query,
        {"$set": {"isActive": payload.isActive, "updatedAt": int(time.time())}},
    )
    if result.matched_count == 0:
        raise HTTPException(404, "El menú ya no está disponible. Recarga la lista de menús.")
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
