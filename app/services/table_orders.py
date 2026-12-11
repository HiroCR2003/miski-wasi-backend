import asyncio
from datetime import datetime
from time import time
from app.db.mongo import col_menus, col_orders
from app.services.catalog_channels import is_drink, offers_menu
from app.services.menu_hours import menu_opening_at
from app.services.order_service import catalog_svc, new_order_id
from app.services.menu_rates import LIMA, rate_price, scheduled_rate
from app.services.pricing import (
    COURSES, available_a_la_carte, carta_price, extra_allowed, menu_item_table_price, price_order, table_price,
)
from app.services.table_order_rules import (
    TableOrderGuard,
    order_fingerprint,
    validate_cart_limits,
)
from app.services.table_sessions import table_session_service


async def get_catalog(*, at=None):
    return await asyncio.gather(
        catalog_svc.get_menus(at=at, methods=("mesa",)), catalog_svc.get_items(), catalog_svc.get_extras()
    )


def menu_has_options(menu, eligible):
    return any(item in eligible for course in COURSES for item in ((menu.get("courses") or {}).get(course) or []))


async def next_table_opening(eligible, at):
    if not eligible:
        return None
    today = datetime.fromtimestamp(at, LIMA).date().isoformat()
    menus = col_menus().find({"isActive": True, "date": {"$gte": today}},
                             {"_id": 0, "date": 1, "serviceHours": 1, "visibleFrom": 1, "courses": 1}).sort("date", 1)
    first_day = None
    first_opening = None
    async for menu in menus:
        if first_day and menu["date"] > first_day:
            break
        opening = menu_opening_at(menu, "mesa")
        if opening is not None and opening > at and menu_has_options(menu, eligible):
            first_day = menu["date"]
            first_opening = min(opening, first_opening) if first_opening is not None else opening
    return first_opening


async def qr_catalog():
    at = time()
    menus, items, extras = await get_catalog(at=at)
    result = public_menu(menus, items, extras, at=at)
    eligible = {item["id"] for item in items if item.get("isActive") is not False and offers_menu(item)}
    result["nextMenuAt"] = None if result["menus"] else await next_table_opening(eligible, at)
    result["serverTime"] = time()
    return result


def public_menu(menus, items, extras, *, at=None):
    active_items = {item["id"]: item for item in items if item.get("isActive") is not False}
    eligible = {item_id for item_id, item in active_items.items() if offers_menu(item)}

    def item_fields(item):
        return {
            "id": item["id"],
            "name": item["name"],
            "imageUrl": item.get("imageUrl"),
            "description": item.get("description"),
        }

    def option(item, **price):
        return {
            **item_fields(item),
            "allowedExtras": [extra["id"] for extra in extras if extra_allowed(extra, item)],
            **price,
        }

    now = time() if at is None else at

    def menu_price(menu):
        rate = scheduled_rate(menu, "mesa", now)
        return {"price": float(rate_price(rate, now)), "tableRate": rate} if rate else {"price": menu["price"]}

    def course_option(item, course):
        if course == "bebida":
            return option(item, surcharge=table_price(item, "surcharge") or 0)
        unit_price = menu_item_table_price(item)
        return option(item, surcharge=0, tableUnitPrice=float(unit_price) if unit_price is not None else None)

    result = {
        "menus": [
            {
                "id": menu["id"],
                "name": menu["name"],
                **menu_price(menu),
                "courses": {
                    course: [
                        course_option(active_items[item_id], course)
                        for item_id in ((menu.get("courses") or {}).get(course) or [])
                        if item_id in eligible
                    ]
                    for course in COURSES
                },
            }
            for menu in menus if menu_has_options(menu, eligible)
        ],
        "cart": [
            {**item_fields(item), "price": carta_price(item, True), "isDrink": True, "allowedExtras": []}
            if is_drink(item) else option(item, price=carta_price(item, True))
            for item in active_items.values() if available_a_la_carte(item)
        ],
    }
    foods = result["cart"] + [item for menu in result["menus"] for course in ("entrada", "fondo")
                              for item in menu["courses"][course]]
    allowed = {extra_id for item in foods for extra_id in item["allowedExtras"]}
    result["extras"] = [
        {**item_fields(extra), "price": table_price(extra, "price"), "isGlobal": bool(extra.get("isGlobal"))}
        for extra in extras if extra["id"] in allowed or extra.get("isGlobal")
    ]
    return result


class TableOrderService:
    def __init__(self):
        self.guard = TableOrderGuard()
        self.index_ready = False

    @staticmethod
    async def priced_cart(body):
        validate_cart_limits(body.cartMenus, body.cart)
        at = time()
        return price_order({
            "cartMenus": body.cartMenus,
            "cart": body.cart,
            "note": (body.note or "").strip() or None,
            "checkout": {"deliveryMethod": "mesa"},
        }, *await get_catalog(at=at), at=at)

    @staticmethod
    def build_order(body, scanned, target, priced):
        return {
            "orderId": new_order_id(random_bytes=8),
            "channel": "mesa",
            "tableId": target["id"],
            "tableCode": target["code"],
            "zone": target["zone"],
            "scannedTableCode": scanned["code"],
            "tableChanged": target["id"] != scanned["id"],
            "customerName": (body.customerName or "").strip() or None,
            "payload": priced,
        }

    async def take(self, body, table, actor):
        order = self.build_order(body, table, table, await self.priced_cart(body))
        return await table_session_service.create_order(order, actor)

    async def submit(self, body, scanned, target, address):
        device = str(body.deviceId)
        await table_session_service.check_blocked(target["id"], device)
        priced = await self.priced_cart(body)
        fingerprint = order_fingerprint(priced)

        with self.guard.reserve(device, address, target["id"], fingerprint, body.confirmDuplicate):
            orders = col_orders()
            if not self.index_ready:
                await orders.create_index(
                    [("deviceId", 1), ("tableId", 1), ("tableFingerprint", 1), ("createdAt", -1)],
                    partialFilterExpression={"channel": "mesa"},
                )
                self.index_ready = True

            order = self.build_order(body, scanned, target, priced)
            order.update(deviceId=device, tableFingerprint=fingerprint)
            return await table_session_service.create_order(order, confirm_duplicate=body.confirmDuplicate)

    async def get(self, order_id, device_id):
        order = await col_orders().find_one({
            "orderId": order_id, "channel": "mesa", "deviceId": str(device_id),
        })
        if not order:
            return None
        await table_session_service.workflow.settle(order["tableId"])
        order = await col_orders().find_one({"_id": order["_id"]})
        return await table_session_service.receipt(order)
