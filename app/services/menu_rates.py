from datetime import datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

LIMA = ZoneInfo("America/Lima")


def scheduled_rate(menu, method, at):
    rule = (menu.get("timePrices") or {}).get(method)
    if not rule:
        return None
    day = datetime.fromtimestamp(at, LIMA).date()
    cutoff = datetime.combine(day, time.fromisoformat(rule["before"]), LIMA).timestamp()
    return {**rule, "cutoffAt": cutoff}


def rate_price(rate, at):
    return Decimal(str(rate["earlyPrice"] if at < rate["cutoffAt"] else rate["regularPrice"]))


def table_checkout_at(payload, at):
    lines = payload.get("cartMenus") or []
    if not any(line.get("tableRate") for line in lines):
        return payload
    updated = []
    adjustment = Decimal(0)
    for line in lines:
        if rate := line.get("tableRate"):
            price = rate_price(rate, at) + Decimal(str(rate["addons"]))
            adjustment += (price - Decimal(str(line["price"]))) * line["qty"]
            line = {**line, "price": float(price)}
        updated.append(line)
    totals = payload["totals"].copy()
    for key in ("menusSubtotal", "subtotal", "total"):
        totals[key] = float(Decimal(str(totals[key])) + adjustment)
    return {
        **payload, "cartMenus": updated, "totals": totals,
        "checkout": {**payload.get("checkout", {}), "granTotal": totals["total"]},
    }
