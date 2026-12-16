from datetime import datetime
from decimal import Decimal
from time import time

from app.services.catalog_channels import is_drink, offers_carta, offers_carta_drink, offers_menu
from app.services.menu_hours import carta_menus, carta_selection, menu_is_open
from app.services.menu_rates import LIMA, rate_price, scheduled_rate


class PricingError(ValueError):
    pass


class PriceChanged(ValueError):
    def __init__(self, total, *, subtotal, delivery_fee, free_delivery_minimum=None):
        self.total = total
        self.subtotal = subtotal
        self.delivery_fee = delivery_fee
        self.free_delivery_minimum = free_delivery_minimum
        super().__init__("El total cambió. Revisa el nuevo importe antes de confirmar el pedido.")


COURSES = ("entrada", "fondo", "bebida")
ITEM_NOTE_LIMIT = 120


def _quantity(line):
    qty = line.get("qty")
    if type(qty) is not int or not 1 <= qty <= 20:
        raise PricingError("Cada línea debe tener una cantidad entera de 1 a 20.")
    return qty


def _lookup(records, record_id, label):
    if not isinstance(record_id, str) or record_id not in records:
        raise PricingError(f"{label} no disponible.")
    return records[record_id]


def _available_item(items, item_id, label):
    item = _lookup(items, item_id, label)
    if item.get("soldOut"):
        raise PricingError(f"{item['name']} está agotado. Elige otra opción.")
    return item


def _money(value):
    return Decimal(str(value)) if value is not None else Decimal(0)


def delivery_terms(menu, configured_minimum=None):
    minimum = _money(menu.get("price", 13)) * 3 if configured_minimum is None else _money(configured_minimum)
    return minimum, _money(menu.get("deliveryFee", 5))


def menu_item_table_price(item):
    price = _money(item.get("tableUnitPrice") or item.get("price"))
    return price if price.is_finite() and price > 0 else None


def _item_note(line):
    note = line.get("note")
    if note is None:
        return ""
    if not isinstance(note, str) or len(note) > ITEM_NOTE_LIMIT:
        raise PricingError(f"La indicación del plato debe tener hasta {ITEM_NOTE_LIMIT} caracteres.")
    return note.strip()


def configured_extra_ids(menus, extras, method):
    channel = "mesa" if method == "mesa" else "takeout"
    allowed = {extra["id"] for extra in extras if (extra.get("channel") or "both") in ("both", channel)}
    return list(dict.fromkeys(
        extra_id for menu in menus for extra_id in (menu.get("extras") or []) if extra_id in allowed
    ))


def table_price(item, field):
    return 0 if item.get("freeAtTable") is True else item.get(field, 0)


def menu_drink_surcharge(menu, item, *, at_table=False):
    if not item or item["id"] == menu.get("defaultDrinkId"):
        return 0
    return table_price(item, "surcharge") if at_table else item.get("surcharge", 0)


def _extras(line, extras_by_id, permitted, at_table):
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
        if extra_id in seen:
            raise PricingError("El adicional está repetido.")
        if extra_id not in permitted:
            raise PricingError(f"{extra['name']} no está disponible para este pedido. Revisa los adicionales.")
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
        single_course not in ("entrada", "fondo") or not picks.get(single_course)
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
        selected[course] = _available_item(items, item_id, "Plato o bebida")

    single_item = selected.get(single_course)
    permitted = configured_extra_ids([menu], extras.values(), method)
    priced_extras, extras_price = _extras(line, extras, permitted, at_table)
    surcharge = _money(menu_drink_surcharge(menu, selected.get("bebida"), at_table=at_table))
    rate = scheduled_rate(menu, method, at) if not single_item else None
    addons = extras_price + surcharge
    base_price = rate_price(rate, at) if rate else _money(menu["price"])
    if single_item:
        base_price = menu_item_table_price(single_item) if at_table else _money(single_item.get("price"))
        if base_price is None or not base_price.is_finite() or base_price <= 0:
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
    if note := _item_note(line):
        priced["note"] = note
    if at_table and rate:
        priced["tableRate"] = {**rate, "addons": float(addons)}
    return priced, unit_price * qty


def available_a_la_carte(item):
    return offers_carta(item) and _money(item.get("price")) > 0


def carta_price(item, at_table):
    return table_price(item, "price") if at_table and is_drink(item) else item["price"]


def included_carta_drink(item_id, selection, items):
    drink = items.get(selection["includedDrinkIds"].get(item_id))
    if drink and is_drink(drink) and drink.get("isActive") is not False and not drink.get("soldOut"):
        return {"id": drink["id"], "name": drink["name"]}
    return None


def _carta_line(line, items, extras, selection, permitted, at_table):
    qty = _quantity(line)
    item = _available_item(items, line.get("itemId"), "Plato")
    if not available_a_la_carte(item):
        raise PricingError("Plato no disponible a la carta.")
    item_is_drink = is_drink(item)
    if item["id"] not in selection["drinkIds" if item_is_drink else "dishIds"]:
        raise PricingError(f"{item['name']} no está en la carta para esta modalidad. Retíralo de tu pedido.")
    base_price = _money(carta_price(item, at_table))

    drink_id = line.get("bebida", "")
    if item_is_drink and (drink_id or line.get("extras")):
        raise PricingError("Agrega las bebidas y sus acompañamientos como productos separados.")
    drink_price = Decimal(0)
    if drink_id != "":
        drink = _available_item(items, drink_id, "Bebida")
        if not offers_carta_drink(drink):
            raise PricingError("Bebida no permitida.")
        if drink_id not in selection["drinkIds"]:
            raise PricingError(f"{drink['name']} no está en la carta para esta modalidad. Cambia la bebida adicional.")
        field = "price" if drink.get("price") else "surcharge"
        drink_price = _money(table_price(drink, field) if at_table else drink.get(field))

    priced_extras, extras_price = _extras(line, extras, permitted, at_table)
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
    if not item_is_drink and (included_drink := included_carta_drink(item["id"], selection, items)):
        priced["includedDrink"] = included_drink
    if note := _item_note(line):
        priced["note"] = note
    return priced, line_total


def price_order(payload, menus, items, extras, *, at=None, free_delivery_minimum=None):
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
    extras_by_id = {extra["id"]: extra for extra in extras}
    priced_menus, menus_subtotal = [], Decimal(0)
    priced_carta, carta_subtotal = [], Decimal(0)

    for line in menu_lines:
        priced, amount = _menu_line(line, menus_by_id, menu_items, extras_by_id, method, at)
        priced_menus.append(priced)
        menus_subtotal += amount
    if carta_lines:
        clock = datetime.fromtimestamp(at, LIMA).strftime("%H:%M")
        active_carta = carta_menus(menus_by_id.values(), method, clock)
        selection = carta_selection(active_carta)
        permitted = configured_extra_ids(active_carta, extras_by_id.values(), method)
        for line in carta_lines:
            priced, amount = _carta_line(line, items_by_id, extras_by_id, selection, permitted, method == "mesa")
            priced_carta.append(priced)
            carta_subtotal += amount

    current_menu = next(iter(menus_by_id.values()), {})
    subtotal = menus_subtotal + carta_subtotal
    delivery_fee = Decimal(0)
    free_delivery_at = None
    if method == "delivery":
        free_delivery_at, regular_fee = delivery_terms(current_menu, free_delivery_minimum)
        if subtotal < free_delivery_at:
            delivery_fee = regular_fee
    total = float(subtotal + delivery_fee)
    expected_total = checkout.get("expectedTotal")
    if method in ("pickup", "delivery") and expected_total is not None:
        if round(_money(expected_total), 2) != round(_money(total), 2):
            raise PriceChanged(
                total, subtotal=float(subtotal), delivery_fee=float(delivery_fee),
                free_delivery_minimum=float(free_delivery_at) if free_delivery_at is not None else None,
            )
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
