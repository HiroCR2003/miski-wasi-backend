from datetime import datetime, timedelta

from app.services.menu_rates import LIMA


DEFAULT_SERVICE_HOURS = {
    "mesa": {"from": "12:00", "until": "16:00"},
    "delivery": {"from": "09:00", "until": "12:00"},
    "pickup": {"from": "09:00", "until": "14:00"},
}
WEB_METHODS = ("delivery", "pickup")


def menu_is_open(menu, method, now):
    hours = menu.get("serviceHours")
    if not hours:
        return now >= (menu.get("visibleFrom") or "00:00")
    window = hours.get(method)
    return bool(window and window["from"] <= now < window["until"])


def carta_menus(menus, method, clock):
    return [
        menu for menu in menus
        if menu.get("isActive") is True
        and (menu.get("serviceHours") or {}).get(method)
        and any((menu.get("courses") or {}).values())
        and menu_is_open(menu, method, clock)
    ]


def carta_is_open(menus, method, clock):
    return bool(carta_menus(menus, method, clock))


def carta_selection(menus):
    included_drinks = {}
    drink_ids = {}
    for menu in menus:
        drinks = (menu.get("courses") or {}).get("bebida") or []
        default_drink = menu.get("defaultDrinkId")
        for dish_id in menu.get("carta") or []:
            included_drinks.setdefault(dish_id, default_drink if default_drink in drinks else None)
        drink_ids.update(dict.fromkeys(drinks))
    return {"dishIds": list(included_drinks), "drinkIds": list(drink_ids), "includedDrinkIds": included_drinks}


def menu_opening_at(menu, method):
    hours = menu.get("serviceHours")
    start = (hours.get(method) or {}).get("from") if hours else menu.get("visibleFrom") or "00:00"
    return _menu_time_at(menu, start)


def menu_closing_at(menu, method):
    hours = menu.get("serviceHours")
    if hours:
        return _menu_time_at(menu, (hours.get(method) or {}).get("until"))
    midnight = _menu_time_at(menu, "00:00")
    return midnight + timedelta(days=1).total_seconds() if midnight is not None else None


def _menu_time_at(menu, clock):
    if not menu.get("date") or not clock:
        return None
    try:
        return datetime.fromisoformat(f"{menu['date']}T{clock}").replace(tzinfo=LIMA).timestamp()
    except ValueError:
        return None
