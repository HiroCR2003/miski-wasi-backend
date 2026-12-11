from datetime import datetime

from fastapi import APIRouter, Response

from app.services.catalog_service import CatalogService
from app.services.delivery_availability import delivery_enabled
from app.services.menu_hours import WEB_METHODS
from app.services.menu_rates import LIMA

router = APIRouter(prefix="/api", tags=["catalog"])
svc = CatalogService()

@router.get("/menus")
async def get_menus(response: Response):
    response.headers["Cache-Control"] = "no-store"
    now = datetime.now(LIMA)
    methods = WEB_METHODS if await delivery_enabled(now.date().isoformat()) else ("pickup",)
    return await svc.get_menus(at=now.timestamp(), methods=methods)

@router.get("/delivery-availability")
async def get_delivery_availability(response: Response):
    response.headers["Cache-Control"] = "no-store"
    day = datetime.now(LIMA).date().isoformat()
    return {"date": day, "enabled": await delivery_enabled(day)}

@router.get("/items")
async def get_items():
    return await svc.get_items()

@router.get("/extras")
async def get_extras():
    return await svc.get_extras()
