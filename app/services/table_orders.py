import asyncio
from datetime import datetime
from time import time
from app.db.mongo import col_menus, col_orders
from app.services.catalog_channels import is_drink, offers_menu
from app.services.menu_hours import carta_menus, carta_selection, menu_closing_at, menu_opening_at
from app.services.order_service import catalog_svc, new_order_id
from app.services.menu_rates import LIMA, rate_price, scheduled_rate
from app.services.pricing import (
    COURSES, PricingError, available_a_la_carte, carta_price, configured_extra_ids, included_carta_drink, menu_drink_surcharge,
    menu_item_table_price, price_order, table_price,
)
from app.services.table_order_rules import (
    TableOrderGuard,
    order_fingerprint,
    validate_cart_limits,
)
from app.services.table_sessions import table_session_service


async def get_catalog(*, at=None):
    return await asyncio.gather(
        catalog_svc.get_menus(at=at, methods=("mesa",)), catalog_svc.get_items(at=at), catalog_svc.get_extras()
    )


def menu_has_options(menu, eligible):
    return any(item in eligible for course in COURSES for item in ((menu.get("courses") or {}).get(course) or []))


def eligible_menu_items(items):
    return {item["id"] for item in items if item.get("isActive") is not False and offers_menu(item)}


def is_qr_menu(menu, eligible):
    return bool((menu.get("serviceHours") or {}).get("mesa")) and menu_has_options(menu, eligible)


async def next_table_opening(eligible, at):
    if not eligible:
        return None
    today = datetime.fromtimestamp(at, LIMA).date().isoformat()
    menus = col_menus().find({"isActive": True, "date": {"$gte": today}},
                             {"_id": 0, "date": 1, "serviceHours": 1, "courses": 1}).sort("date", 1)
    first_day = None
    first_opening = None
    async for menu in menus:
        if first_day and menu["date"] > first_day:
            break
        opening = menu_opening_at(menu, "mesa")
        if opening is not None and opening > at and is_qr_menu(menu, eligible):
            first_day = menu["date"]
            first_opening = min(opening, first_opening) if first_opening is not None else opening
    return first_opening


async def qr_catalog():
    at = time()
    menus, items, extras = await get_catalog(at=at)
    eligible = eligible_menu_items(items)
    menus = [menu for menu in menus if is_qr_menu(menu, eligible)]
    result = public_menu(menus, items, extras, at=at, include_carta=bool(menus))
    next_opening = None if menus else await next_table_opening(eligible, at)
    closings = (menu_closing_at(menu, "mesa") for menu in menus)
    next_closing = min((closing for closing in closings if closing is not None and closing > at), default=None)
    return {**result, "nextMenuAt": next_opening, "nextMenuCloseAt": next_closing, "serverTime": time()}


def public_menu(menus, items, extras, *, at=None, include_carta=True):
    eligible = eligible_menu_items(items)
    visible = {item["id"]: item for item in items if item.get("isActive") is not False
               and (not item.get("soldOut") or item.get("showSoldOut"))}

    def item_fields(item):
        return {
            "id": item["id"],
            "name": item["name"],
            "imageUrl": item.get("imageUrl"),
            "description": item.get("description"),
            **({"soldOut": True} if item.get("soldOut") else {}),
        }

    def option(item, **price):
        return {**item_fields(item), **price}

    now = time() if at is None else at
    clock = datetime.fromtimestamp(now, LIMA).strftime("%H:%M")
    active_carta = carta_menus(menus, "mesa", clock) if include_carta else []
    selection = carta_selection(active_carta)
    carta_extra_ids = configured_extra_ids(active_carta, extras, "mesa")
    carta_dishes = [
        visible[item_id] for item_id in selection["dishIds"]
        if item_id in visible and not is_drink(visible[item_id]) and available_a_la_carte(visible[item_id])
    ]
    carta_drinks = [
        visible[item_id] for item_id in selection["drinkIds"]
        if item_id in visible and is_drink(visible[item_id]) and available_a_la_carte(visible[item_id])
    ]

    def menu_price(menu):
        rate = scheduled_rate(menu, "mesa", now)
        return {"price": float(rate_price(rate, now)), "tableRate": rate} if rate else {"price": menu["price"]}

    def course_option(menu, item, course):
        if course == "bebida":
            return option(item, surcharge=menu_drink_surcharge(menu, item, at_table=True) or 0)
        unit_price = menu_item_table_price(item)
        return option(item, surcharge=0, tableUnitPrice=float(unit_price) if unit_price is not None else None)

    result = {
        "menus": [
            {
                "id": menu["id"],
                "name": menu["name"],
                "defaultDrinkId": menu.get("defaultDrinkId"),
                "extraIds": configured_extra_ids([menu], extras, "mesa"),
                **menu_price(menu),
                "hasMainCourse": bool((menu.get("courses") or {}).get("fondo")),
                "courses": {
                    course: [
                        course_option(menu, visible[item_id], course)
                        for item_id in ((menu.get("courses") or {}).get(course) or [])
                        if item_id in eligible and item_id in visible
                    ]
                    for course in COURSES
                },
            }
            for menu in menus if menu_has_options(menu, eligible)
        ],
        "cart": [
            *[option(item, price=carta_price(item, True), includedDrink=included_carta_drink(item["id"], selection, visible))
              for item in carta_dishes],
            *[option(item, price=carta_price(item, True), isDrink=True) for item in carta_drinks],
        ],
        "cartaExtraIds": carta_extra_ids,
    }
    allowed = set(carta_extra_ids).union(extra_id for menu in result["menus"] for extra_id in menu["extraIds"])
    result["extras"] = [
        {**item_fields(extra), "price": table_price(extra, "price")}
        for extra in extras if extra["id"] in allowed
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
        menus, items, extras = await get_catalog(at=at)
        eligible = eligible_menu_items(items)
        menus = [menu for menu in menus if is_qr_menu(menu, eligible)]
        if not menus:
            raise PricingError("Por ahora no hay pedidos disponibles para mesa.")
        return price_order({
            "cartMenus": body.cartMenus,
            "cart": body.cart,
            "note": (body.note or "").strip() or None,
            "checkout": {"deliveryMethod": "mesa"},
        }, menus, items, extras, at=at)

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
