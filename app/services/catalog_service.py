import asyncio
from datetime import datetime

from app.db.mongo import col_menus, col_items, col_extras
from app.services.catalog_channels import offers_menu
from app.services.delivery_availability import delivery_enabled
from app.services.dish_stock import daily_dish_stock, hidden_dish_ids
from app.services.menu_hours import WEB_METHODS, carta_menus, menu_closing_at, menu_is_open, menu_opening_at
from app.services.menu_rates import LIMA

def today_str_lima() -> str:
    return datetime.now(LIMA).date().isoformat()


def has_menu_options(menu, hidden):
    return any(item_id not in hidden for choices in (menu.get("courses") or {}).values()
               for item_id in (choices or []))


def visible_menus(menus, stock):
    hidden = hidden_dish_ids(stock)
    for menu in menus:
        courses = menu.get("courses") or {}
        menu["requiredCourses"] = [course for course in ("entrada", "fondo") if courses.get(course)]
        menu["courses"] = {course: [item_id for item_id in (choices or []) if item_id not in hidden]
                           for course, choices in courses.items()}
        menu["carta"] = [item_id for item_id in menu.get("carta") or [] if item_id not in hidden]
    return menus


async def filter_menu_options(menus):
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


class CatalogService:
    async def get_menus(self, *, at: float | None = None, methods=WEB_METHODS):
        now = datetime.now(LIMA) if at is None else datetime.fromtimestamp(at, LIMA)
        menus = await self.get_published_menus(now.date().isoformat())
        clock = now.strftime("%H:%M")
        return [menu for menu in menus if any(menu_is_open(menu, method, clock) for method in methods)]

    async def get_published_menus(self, day):
        cursor = col_menus().find({"isActive": True, "date": day}, {"_id": 0}).sort("createdAt", -1)
        menus = await cursor.to_list(length=1000)
        await filter_menu_options(menus)
        return menus

    async def get_web_transitions(self, now, menus, methods, open_carta, stock, *, future_methods=WEB_METHODS):
        at = now.timestamp()
        clock = now.strftime("%H:%M")
        hidden = hidden_dish_ids(stock)
        open_menu = {
            method: [menu for menu in menus if menu_is_open(menu, method, clock) and has_menu_options(menu, hidden)]
            for method in methods
        }

        def next_close(open_by_method):
            closings = (menu_closing_at(menu, method) for method, active in open_by_method.items() for menu in active)
            return min((closing for closing in closings if closing is not None and closing > at), default=None)

        need_menu = not any(open_menu.values())
        need_carta = not open_carta
        next_menu = next_carta = None
        if need_menu or need_carta:
            next_menu, next_carta = await self._next_web_openings(
                now, methods, hidden, need_menu, need_carta, future_methods,
            )
        return {
            "nextMenuAt": next_menu,
            "nextMenuCloseAt": next_close(open_menu),
            "nextCartaAt": next_carta,
            "nextCartaCloseAt": next_close(open_carta),
        }

    async def _next_web_openings(self, now, today_methods, today_hidden, need_menu, need_carta, future_methods):
        collection = col_menus()
        today = now.date().isoformat()
        at = now.timestamp()
        days = await collection.distinct("date", {"isActive": True, "date": {"$gte": today}})
        next_menu = next_carta = None
        for day in sorted(days):
            if day == today:
                methods, hidden = today_methods, today_hidden
            else:
                if "delivery" in future_methods:
                    enabled, stock = await asyncio.gather(delivery_enabled(day), daily_dish_stock(day))
                    methods = future_methods if enabled else tuple(method for method in future_methods if method != "delivery")
                else:
                    stock = await daily_dish_stock(day)
                    methods = future_methods
                hidden = hidden_dish_ids(stock)
            cursor = collection.find(
                {"isActive": True, "date": day},
                {"_id": 0, "isActive": 1, "date": 1, "serviceHours": 1, "visibleFrom": 1, "courses": 1},
            ).sort("createdAt", -1)
            menus = await cursor.to_list(length=1000)
            await filter_menu_options(menus)
            menu_openings, carta_openings = [], []
            for menu in menus:
                for method in methods:
                    opening = menu_opening_at(menu, method)
                    if opening is None or opening <= at:
                        continue
                    clock = datetime.fromtimestamp(opening, LIMA).strftime("%H:%M")
                    if need_menu and menu_is_open(menu, method, clock) and has_menu_options(menu, hidden):
                        menu_openings.append(opening)
                    if need_carta and carta_menus([menu], method, clock):
                        carta_openings.append(opening)
            if menu_openings:
                next_menu, need_menu = min(menu_openings), False
            if carta_openings:
                next_carta, need_carta = min(carta_openings), False
            if not (need_menu or need_carta):
                break
        return next_menu, next_carta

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
