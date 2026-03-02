from fastapi import APIRouter
from app.services.catalog_service import CatalogService

router = APIRouter(prefix="/api", tags=["catalog"])
svc = CatalogService()

@router.get("/menus")
async def get_menus():
    return await svc.get_menus()

@router.get("/items")
async def get_items():
    return await svc.get_items()

@router.get("/extras")
async def get_extras():
    return await svc.get_extras()