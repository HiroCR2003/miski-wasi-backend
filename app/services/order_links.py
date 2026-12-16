from datetime import datetime, timedelta
import secrets
import re
import unicodedata

from app.db.mongo import get_db
from app.services.catalog_service import has_menu_options, visible_menus
from app.services.dish_stock import daily_dish_stock, hidden_dish_ids
from app.services.menu_hours import carta_menus, carta_selection, menu_closing_at, menu_is_open
from app.services.menu_rates import LIMA
from app.services.pricing import configured_extra_ids


class OrderLinkUnavailable(ValueError):
    pass


def order_links():
    return get_db()["order_links"]


def new_order_link_id(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:36].rstrip("-")
    return f"{slug or 'pedidos'}-{secrets.token_urlsafe(12)}"


async def load_order_link(link_id, *, require_active=False):
    record = await order_links().find_one({"_id": link_id})
    if record is None:
        raise LookupError("No encontramos este enlace de pedidos.")
    if require_active and not record["active"]:
        raise OrderLinkUnavailable("Este enlace está pausado.")
    return {**{key: value for key, value in record.items() if key != "_id"}, "id": record["_id"]}


def custom_hours(link, now):
    schedule = link["schedule"]
    if now.weekday() not in schedule["days"]:
        return None
    return {"from": schedule["start"], "until": schedule["end"]}


def next_custom_opening(link, now):
    schedule = link["schedule"]
    for offset in range(8):
        day = now.date() + timedelta(days=offset)
        if day.weekday() not in schedule["days"]:
            continue
        candidate = datetime.fromisoformat(f"{day}T{schedule['start']}").replace(tzinfo=LIMA)
        if candidate > now:
            return candidate.timestamp()
    return None


async def menus_for_order_link(catalog, link, now, *, preview=False):
    custom = link["schedule"]["mode"] == "custom"
    hours = custom_hours(link, now) if custom else None
    clock = now.strftime("%H:%M")
    if custom and not preview and (not hours or not hours["from"] <= clock < hours["until"]):
        raise OrderLinkUnavailable("El enlace está fuera de su horario de pedidos.")

    menus = await catalog.get_published_menus(now.date().isoformat())
    menus = [menu for menu in menus if not menu.get("serviceHours") or menu["serviceHours"].get("pickup")]
    rate = link.get("rate") or {}
    if rate.get("mode") == "custom":
        pickup_rate = {key: rate[key] for key in ("before", "earlyPrice", "regularPrice")}
        menus = [{**menu, "timePrices": {**(menu.get("timePrices") or {}), "pickup": pickup_rate}} for menu in menus]
    if custom:
        pickup = hours or {"from": link["schedule"]["start"], "until": link["schedule"]["end"]}
        return [{**menu, "serviceHours": {"pickup": pickup}} for menu in menus]
    return menus


async def order_link_catalog(catalog, link, now, items, extras):
    stock = await daily_dish_stock(now.date().isoformat())
    menus = await menus_for_order_link(catalog, link, now, preview=True)
    clock = now.strftime("%H:%M")
    custom = link["schedule"]["mode"] == "custom"
    accepting = link["active"] and (not custom or custom_hours(link, now) is not None)
    open_menus = [menu for menu in menus if accepting and menu_is_open(menu, "pickup", clock)]
    hidden = hidden_dish_ids(stock)
    available_menus = [menu for menu in open_menus if has_menu_options(menu, hidden)]
    carta = carta_menus(open_menus, "pickup", clock)
    closings = (menu_closing_at(menu, "pickup") for menu in [*available_menus, *carta])
    closes_at = max((closing for closing in closings if closing is not None), default=None)
    next_at = None
    if link["active"] and not (available_menus or carta):
        if custom:
            next_at = next_custom_opening(link, now)
        else:
            transitions = await catalog.get_web_transitions(now, menus, ("pickup",), {}, stock, future_methods=("pickup",))
            openings = [transitions[key] for key in ("nextMenuAt", "nextCartaAt") if transitions[key] is not None]
            next_at = min(openings, default=None)
    return {
        "link": {
            "id": link["id"], "name": link["name"], "deliveryPoint": link["deliveryPoint"],
            "active": link["active"], "schedule": link["schedule"],
            "openMenuIds": [menu["id"] for menu in available_menus], "openCarta": bool(carta),
            "closesAt": closes_at, "nextOpeningAt": next_at,
            "cartaSelection": carta_selection(carta),
            "previewCarta": carta_selection(menus),
            "cartaExtras": configured_extra_ids(carta, extras, "pickup"),
            "previewCartaExtras": configured_extra_ids(menus, extras, "pickup"),
            "serverTime": now.timestamp(),
        },
        "menus": visible_menus(menus, stock),
        "items": [{key: value for key, value in item.items() if key != "showSoldOut"}
                  for item in items if item["id"] not in hidden],
        "extras": extras,
    }
