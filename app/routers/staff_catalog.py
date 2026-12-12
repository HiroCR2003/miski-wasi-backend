from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app.core.admin_auth import ORDER_ROLES, require_role, staff_actor
from app.core.ws_manager import manager
from app.db.mongo import col_dish_stock, col_items, col_menus
from app.services.dish_stock import DishStockConflict, change_dish_stock
from app.services.menu_rates import LIMA
from app.services.pricing import available_a_la_carte

router = APIRouter(prefix="/api/staff/catalog", tags=["staff-catalog"])
staff_only = Depends(require_role(*ORDER_ROLES))
CATALOG_FIELDS = {"_id": 0, "id": 1, "name": 1, "category": 1, "menuType": 1, "price": 1}
STALE_STOCK = "La disponibilidad cambió. Revisa el estado actualizado antes de confirmar."


class DishStockIn(BaseModel):
    date: str
    revision: int = Field(ge=0)
    soldOut: bool
    showSoldOut: bool = True


@router.get("/availability", dependencies=[staff_only])
async def list_availability(response: Response):
    response.headers["Cache-Control"] = "no-store"
    day = datetime.now(LIMA).date().isoformat()
    stock = {doc["itemId"]: doc async for doc in col_dish_stock().find({"date": day}, {"_id": 0})}
    menu_ids = {
        item_id
        async for menu in col_menus().find({"date": day, "isActive": True}, {"_id": 0, "courses": 1})
        for options in (menu.get("courses") or {}).values()
        for item_id in (options or [])
    }
    dishes = []
    async for item in col_items().find({"isActive": {"$ne": False}}, CATALOG_FIELDS).sort("name", 1):
        item_id = item["id"]
        in_menu, in_carta = item_id in menu_ids, available_a_la_carte(item)
        if in_menu or in_carta or item_id in stock:
            dishes.append({**item, "inMenu": in_menu, "inCarta": in_carta, "stock": stock.get(item_id)})
    return {"date": day, "dishes": dishes}


@router.patch("/availability/{item_id}")
async def update_availability(item_id: str, body: DishStockIn, background_tasks: BackgroundTasks,
                              session: dict = staff_only):
    now = datetime.now(LIMA)
    day = now.date().isoformat()
    if body.date != day:
        raise HTTPException(status_code=409, detail=STALE_STOCK)
    item = await col_items().find_one({"id": item_id, "isActive": {"$ne": False}}, {"_id": 1, "name": 1})
    if not item:
        raise HTTPException(status_code=404, detail="El plato ya no está disponible en el catálogo.")
    try:
        actor = staff_actor(session)
        stock = await change_dish_stock(
            day, item_id, body.revision, body.soldOut,
            body.showSoldOut if body.soldOut else True, actor, now.timestamp(),
        )
    except DishStockConflict as exc:
        raise HTTPException(status_code=409, detail=STALE_STOCK) from exc
    previous = stock["history"][-2] if len(stock["history"]) > 1 else {}
    background_tasks.add_task(manager.broadcast, {
        "type": "dish_availability_changed",
        "itemId": item_id, "name": item["name"], "staffName": actor["name"],
        "becameSoldOut": stock["soldOut"] and not previous.get("soldOut"),
    })
    return stock
