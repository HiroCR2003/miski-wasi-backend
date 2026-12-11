from datetime import datetime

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

def menu_opening_at(menu, method):
    hours = menu.get("serviceHours")
    start = (hours.get(method) or {}).get("from") if hours else menu.get("visibleFrom") or "00:00"
    if not menu.get("date") or not start:
        return None
    try:
        return datetime.fromisoformat(f"{menu['date']}T{start}").replace(tzinfo=LIMA).timestamp()
    except ValueError:
        return None
