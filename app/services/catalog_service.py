from datetime import datetime

from app.db.mongo import col_menus, col_items, col_extras
from app.services.catalog_channels import offers_menu
from app.services.dish_stock import daily_dish_stock
from app.services.menu_hours import WEB_METHODS, menu_is_open
from app.services.menu_rates import LIMA

def today_str_lima() -> str:
    return datetime.now(LIMA).date().isoformat()

class CatalogService:
    async def get_menus(self, *, at: float | None = None, methods=WEB_METHODS):
        now = datetime.now(LIMA) if at is None else datetime.fromtimestamp(at, LIMA)
        cursor = col_menus().find(
            {
                "isActive": True,
                "date": now.date().isoformat(),
            }, 
            {"_id": 0}
        ).sort([
            ("createdAt", -1), # Si hay 2 menús hoy (ej. Económico y Ejecutivo), ordena por el más nuevo
        ])
        clock = now.strftime("%H:%M")
        menus = [menu for menu in await cursor.to_list(length=1000)
                 if any(menu_is_open(menu, method, clock) for method in methods)]
        picks = {item_id for menu in menus for options in (menu.get("courses") or {}).values()
                 for item_id in (options or [])}
        if picks:
            eligible = {
                item["id"] async for item in col_items().find(
                    {"id": {"$in": list(picks)}, "isActive": {"$ne": False}},
                    {"_id": 0, "id": 1, "menuType": 1},
                ) if offers_menu(item)
            }
            for menu in menus:
                menu["courses"] = {
                    course: [item_id for item_id in (options or []) if item_id in eligible]
                    for course, options in (menu.get("courses") or {}).items()
                }
        return menus

    async def get_items(self, *, at=None):
        day = today_str_lima() if at is None else datetime.fromtimestamp(at, LIMA).date().isoformat()
        items = await col_items().find({}, {"_id": 0}).to_list(length=5000)
        stock = await daily_dish_stock(day)
        for item in items:
            availability = stock.get(item["id"])
            if availability and availability["soldOut"]:
                item["soldOut"] = True
                item["showSoldOut"] = availability["showSoldOut"]
        return items

    async def get_extras(self):
        return await col_extras().find({}, {"_id": 0}).to_list(length=2000)
