import asyncio
from datetime import datetime

from fastapi import APIRouter, Response

from app.services.catalog_service import CatalogService, visible_menus
from app.services.delivery_availability import delivery_enabled, get_free_delivery_minimum
from app.services.dish_stock import daily_dish_stock
from app.services.menu_hours import WEB_METHODS, carta_menus, carta_selection
from app.services.menu_rates import LIMA
from app.services.pricing import configured_extra_ids, delivery_terms

router = APIRouter(prefix="/api", tags=["catalog"])
svc = CatalogService()

@router.get("/menus")
async def get_menus(response: Response):
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(LIMA)
    day = now.date().isoformat()
    methods = WEB_METHODS if await delivery_enabled(day) else ("pickup",)
    menus, stock = await asyncio.gather(svc.get_menus(at=now.timestamp(), methods=methods), daily_dish_stock(day))
    return visible_menus(menus, stock)

@router.get("/delivery-availability")
async def get_delivery_availability(response: Response):
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(LIMA)
    day = now.date().isoformat()
    enabled, configured_minimum = await asyncio.gather(delivery_enabled(day), get_free_delivery_minimum())
    methods = WEB_METHODS if enabled else ("pickup",)
    menus, stock = await asyncio.gather(svc.get_menus(at=now.timestamp(), methods=methods), daily_dish_stock(day))
    clock = now.strftime("%H:%M")
    open_menus = {method: active for method in methods if (active := carta_menus(menus, method, clock))}
    transitions = await svc.get_web_transitions(now, menus, methods, open_menus, stock)
    extras = await svc.get_extras() if any(menu.get("extras") for active in open_menus.values() for menu in active) else []
    minimum, fee = delivery_terms(next((menu for menu in menus if menu.get("isActive") is True), {}), configured_minimum)
    return {
        "date": day,
        "enabled": enabled,
        "freeDeliveryMinimum": float(minimum),
        "deliveryFee": float(fee),
        "availableMethods": list(open_menus),
        "serverTime": datetime.now(LIMA).timestamp(),
        **transitions,
        "cartaByMethod": {method: carta_selection(active) for method, active in open_menus.items()},
        "extraIdsByMethod": {
            method: configured_extra_ids(active, extras, method) for method, active in open_menus.items()
        },
    }

@router.get("/items")
async def get_items(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return [{key: value for key, value in item.items() if key != "showSoldOut"}
            for item in await svc.get_items() if not item.get("soldOut") or item.get("showSoldOut")]

@router.get("/extras")
async def get_extras(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await svc.get_extras()
