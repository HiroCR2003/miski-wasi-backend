from decimal import Decimal
import re
from time import time
from unicodedata import normalize

from app.services.menu_rates import rate_price, scheduled_rate


class PricingError(ValueError):
    pass


class PriceChanged(ValueError):
    def __init__(self, total):
        self.total = total
        super().__init__("El total cambió. Revisa el nuevo importe antes de confirmar el pedido.")


COURSES = ("entrada", "fondo", "bebida")


def _quantity(line):
    qty = line.get("qty")
    if type(qty) is not int or not 1 <= qty <= 20:
        raise PricingError("Cada línea debe tener una cantidad entera de 1 a 20.")
    return qty


def _lookup(records, record_id, label):
    if not isinstance(record_id, str) or record_id not in records:
        raise PricingError(f"{label} no disponible.")
    return records[record_id]


def _money(value):
    return Decimal(str(value)) if value is not None else Decimal(0)


def extra_allowed(extra, item):
    return extra.get("isGlobal") or extra["id"] in ((item or {}).get("allowedExtras") or [])


def table_price(item, field):
    free = item.get("freeAtTable")
    if free is None:
        complimentary = {
            "aji", "aji extra", "aji adicional", "extra aji",
            "refresco", "refresco extra", "refresco adicional", "extra refresco",
        }
        labels = (str(item.get(key) or "") for key in ("id", "name"))
        free = any(
            " ".join(re.findall(r"[a-z]+", normalize("NFKD", label).encode("ascii", "ignore").decode().lower()))
            in complimentary
            for label in labels
        )
    return 0 if free else item.get(field, 0)


def _extras(line, extras_by_id, item, at_table):
    requested = line.get("extras", [])
    if not isinstance(requested, list):
        raise PricingError("Extras inválidos.")

    priced = []
    seen = set()
    for entry in requested:
        if not isinstance(entry, dict):
            raise PricingError("Extra inválido.")
        extra = _lookup(extras_by_id, entry.get("id"), "Extra")
        extra_id = extra["id"]
        if extra_id in seen or not extra_allowed(extra, item):
            raise PricingError("Extra no permitido o repetido.")
        seen.add(extra_id)
        price = table_price(extra, "price") if at_table else extra["price"]
        priced.append({"id": extra_id, "name": extra["name"], "price": price})
    return priced, sum(_money(extra["price"]) for extra in priced)


def _menu_line(line, menus, items, extras, method, at):
    at_table = method == "mesa"
    qty = _quantity(line)
    menu = _lookup(menus, line.get("menuId"), "Menú")
    picks = line.get("picks", {})
    if not isinstance(picks, dict) or picks.keys() - set(COURSES):
        raise PricingError("Selecciones de menú inválidas.")

    courses = menu.get("courses") or {}
    selected = {}
    for course in COURSES:
        item_id = picks.get(course, "")
        options = courses.get(course) or []
        if at_table:
            options = [option for option in options if option in items]
        optional_course = "entrada" if at_table else "bebida"
        if item_id == "" and (course == optional_course or not options):
            continue
        if item_id not in options:
            raise PricingError(f"La selección de {course} no pertenece al menú.")
        selected[course] = _lookup(items, item_id, "Plato o bebida")

    priced_extras, extras_price = _extras(line, extras, selected.get("fondo"), at_table)
    drink = selected.get("bebida", {})
    surcharge = _money(table_price(drink, "surcharge") if at_table else drink.get("surcharge"))
    rate = scheduled_rate(menu, method, at) if method != "delivery" else None
    addons = extras_price + surcharge
    unit_price = (rate_price(rate, at) if rate else _money(menu["price"])) + addons
    priced = {
        "cartId": line.get("cartId"),
        "menuId": menu["id"],
        "name": menu["name"],
        "picks": {course: selected.get(course, {}).get("id", "") for course in COURSES},
        "extras": priced_extras,
        "qty": qty,
        "price": float(unit_price),
    }
    priced["pickNames"] = {course: item["name"] for course, item in selected.items()}
    if at_table and rate:
        priced["tableRate"] = {**rate, "addons": float(addons)}
    return priced, unit_price * qty


def _is_drink(item):
    category = str(item.get("category") or "").lower()
    return "bebida" in category or "refresco" in category


def available_a_la_carte(item):
    category = str(item.get("category") or "").lower()
    menu_type = str(item.get("menuType") or "").lower()
    return (category == "carta" or menu_type == "carta") and _money(item.get("price")) > 0 and not _is_drink(item)


def _carta_line(line, items, extras, at_table):
    qty = _quantity(line)
    item = _lookup(items, line.get("itemId"), "Plato")
    if not available_a_la_carte(item):
        raise PricingError("Plato no disponible a la carta.")
    base_price = _money(item["price"])

    drink_id = line.get("bebida", "")
    drink_price = Decimal(0)
    if drink_id != "":
        drink = _lookup(items, drink_id, "Bebida")
        if not _is_drink(drink):
            raise PricingError("Bebida no permitida.")
        field = "price" if drink.get("price") else "surcharge"
        drink_price = _money(table_price(drink, field) if at_table else drink.get(field))

    priced_extras, extras_price = _extras(line, extras, item, at_table)
    line_total = (base_price + drink_price + extras_price) * qty
    return {
        "id": line.get("id"),
        "itemId": item["id"],
        "name": item["name"],
        "price": float(base_price),
        "extras": priced_extras,
        "bebida": drink_id,
        "drinkName": items[drink_id]["name"] if drink_id else None,
        "qty": qty,
        "lineTotal": float(line_total),
    }, line_total


def price_order(payload, menus, items, extras, *, at=None):
    """Price a checkout from the catalog, with menus in current display order."""
    menu_lines, carta_lines = payload.get("cartMenus", []), payload.get("cart", [])
    if not menu_lines and not carta_lines:
        raise PricingError("El pedido está vacío.")

    checkout = payload.get("checkout", {})
    method = checkout.get("deliveryMethod", "delivery")
    if method not in ("delivery", "pickup", "mesa"):
        raise PricingError("Método de entrega inválido.")
    at = time() if at is None else at

    menus_by_id = {menu["id"]: menu for menu in menus if menu.get("isActive") is True}
    items_by_id = {item["id"]: item for item in items if item.get("isActive") is not False}
    extras_by_id = {extra["id"]: extra for extra in extras if extra.get("isActive") is not False}
    priced_menus, menus_subtotal = [], Decimal(0)
    priced_carta, carta_subtotal = [], Decimal(0)

    for line in menu_lines:
        priced, amount = _menu_line(line, menus_by_id, items_by_id, extras_by_id, method, at)
        priced_menus.append(priced)
        menus_subtotal += amount
    for line in carta_lines:
        priced, amount = _carta_line(line, items_by_id, extras_by_id, method == "mesa")
        priced_carta.append(priced)
        carta_subtotal += amount

    current_menu = next(iter(menus_by_id.values()), {})
    subtotal = menus_subtotal + carta_subtotal
    free_delivery_at = _money(current_menu.get("price", 13)) * 3
    delivery_fee = Decimal(0)
    if method == "delivery" and subtotal < free_delivery_at:
        delivery_fee = _money(current_menu.get("deliveryFee", 5))
    total = float(subtotal + delivery_fee)
    expected_total = checkout.get("expectedTotal")
    if method == "pickup" and expected_total is not None and round(_money(expected_total), 2) != round(_money(total), 2):
        raise PriceChanged(total)
    return {
        **payload,
        "cartMenus": priced_menus,
        "cart": priced_carta,
        "totals": {
            "menusSubtotal": float(menus_subtotal),
            "cartaSubtotal": float(carta_subtotal),
            "subtotal": float(subtotal),
            "deliveryFee": float(delivery_fee),
            "total": total,
        },
        "checkout": {**checkout, "granTotal": total},
    }
