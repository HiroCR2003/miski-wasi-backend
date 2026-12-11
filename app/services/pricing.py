from datetime import datetime
from decimal import Decimal
import re
from time import time
from unicodedata import normalize

from app.services.catalog_channels import is_drink, offers_carta, offers_carta_drink, offers_menu
from app.services.menu_hours import menu_is_open
from app.services.menu_rates import LIMA, rate_price, scheduled_rate


class PricingError(ValueError):
    pass


class PriceChanged(ValueError):
    def __init__(self, total):
        self.total = total
        super().__init__("El total cambió. Revisa el nuevo importe antes de confirmar el pedido.")


COURSES = ("entrada", "fondo", "bebida")
TABLE_ITEM_NOTE_LIMIT = 120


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


def menu_item_table_price(item):
    price = _money(item.get("tableUnitPrice") or item.get("price"))
    return price if price.is_finite() and price > 0 else None


def _table_item_note(line, at_table):
    note = line.get("note")
    if not at_table or note is None:
        return ""
    if not isinstance(note, str) or len(note) > TABLE_ITEM_NOTE_LIMIT:
        raise PricingError(f"La indicación del plato debe tener hasta {TABLE_ITEM_NOTE_LIMIT} caracteres.")
    return note.strip()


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
    if not menu_is_open(menu, method, datetime.fromtimestamp(at, LIMA).strftime("%H:%M")):
        raise PricingError(f"{menu['name']} no está disponible en este horario para la modalidad elegida.")
    picks = line.get("picks", {})
    if not isinstance(picks, dict) or picks.keys() - set(COURSES):
        raise PricingError("Selecciones de menú inválidas.")
    single_course = line.get("singleCourse")
    if single_course is not None and (
        not at_table or single_course not in ("entrada", "fondo") or not picks.get(single_course)
        or any(picks.get(course) for course in COURSES if course != single_course)
    ):
        raise PricingError("Elige una entrada o un segundo para pedirlo por separado.")

    courses = menu.get("courses") or {}
    selected = {}
    optional_courses = {"entrada", "bebida"} if at_table else {"bebida"}
    for course in COURSES:
        item_id = picks.get(course, "")
        options = [option for option in (courses.get(course) or []) if option in items]
        if item_id == "" and (single_course or course in optional_courses or not options):
            continue
        if item_id not in options:
            raise PricingError(f"La selección de {course} no pertenece al menú.")
        selected[course] = _lookup(items, item_id, "Plato o bebida")

    single_item = selected.get(single_course)
    priced_extras, extras_price = _extras(line, extras, single_item or selected.get("fondo"), at_table)
    drink = selected.get("bebida", {})
    surcharge = _money(table_price(drink, "surcharge") if at_table else drink.get("surcharge"))
    rate = scheduled_rate(menu, method, at) if not single_item and method != "delivery" else None
    addons = extras_price + surcharge
    base_price = rate_price(rate, at) if rate else _money(menu["price"])
    if single_item:
        base_price = menu_item_table_price(single_item)
        if base_price is None:
            raise PricingError("Este plato aún no tiene precio para pedirlo por separado.")
    unit_price = base_price + addons
    priced = {
        "cartId": line.get("cartId"),
        "menuId": menu["id"],
        "name": single_item["name"] if single_item else menu["name"],
        "picks": {course: selected.get(course, {}).get("id", "") for course in COURSES},
        "extras": priced_extras,
        "qty": qty,
        "price": float(unit_price),
    }
    priced["pickNames"] = {course: item["name"] for course, item in selected.items()}
    if single_course:
        priced["singleCourse"] = single_course
    if note := _table_item_note(line, at_table):
        priced["note"] = note
    if at_table and rate:
        priced["tableRate"] = {**rate, "addons": float(addons)}
    return priced, unit_price * qty


def available_a_la_carte(item):
    return offers_carta(item) and _money(item.get("price")) > 0


def carta_price(item, at_table):
    return table_price(item, "price") if at_table and is_drink(item) else item["price"]


def _carta_line(line, items, extras, at_table):
    qty = _quantity(line)
    item = _lookup(items, line.get("itemId"), "Plato")
    if not available_a_la_carte(item):
        raise PricingError("Plato no disponible a la carta.")
    base_price = _money(carta_price(item, at_table))

    drink_id = line.get("bebida", "")
    if is_drink(item) and (drink_id or line.get("extras")):
        raise PricingError("Agrega las bebidas y sus acompañamientos como productos separados.")
    drink_price = Decimal(0)
    if drink_id != "":
        drink = _lookup(items, drink_id, "Bebida")
        if not offers_carta_drink(drink):
            raise PricingError("Bebida no permitida.")
        field = "price" if drink.get("price") else "surcharge"
        drink_price = _money(table_price(drink, field) if at_table else drink.get(field))

    priced_extras, extras_price = _extras(line, extras, item, at_table)
    line_total = (base_price + drink_price + extras_price) * qty
    priced = {
        "id": line.get("id"),
        "itemId": item["id"],
        "name": item["name"],
        "price": float(base_price),
        "extras": priced_extras,
        "bebida": drink_id,
        "drinkName": items[drink_id]["name"] if drink_id else None,
        "qty": qty,
        "lineTotal": float(line_total),
    }
    if note := _table_item_note(line, at_table):
        priced["note"] = note
    return priced, line_total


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
    menu_items = {key: item for key, item in items_by_id.items() if offers_menu(item)}
    extras_by_id = {extra["id"]: extra for extra in extras if extra.get("isActive") is not False}
    priced_menus, menus_subtotal = [], Decimal(0)
    priced_carta, carta_subtotal = [], Decimal(0)

    for line in menu_lines:
        priced, amount = _menu_line(line, menus_by_id, menu_items, extras_by_id, method, at)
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
