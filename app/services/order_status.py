PICKUP_READY = "listo_recojo"
PREPARATION_STATUSES = {None, "created", "preparando"}


class InvalidWebOrderTransition(ValueError):
    pass


def is_pickup_order(order):
    return (order.get("channel") not in {"mesa", "enlace"} and not order.get("orderLink")
            and ((order.get("payload") or {}).get("checkout") or {}).get("deliveryMethod") == "pickup")


def normalize_pickup_status(status):
    # Older clients and orders use the dispatch state for counter pickup.
    return PICKUP_READY if status == "en_camino" else status


def pickup_transition(current, requested):
    current = normalize_pickup_status(current)
    next_status = normalize_pickup_status(requested)
    if current == next_status:
        return next_status, False

    allowed = {"cancelado"} if current in PREPARATION_STATUSES or current == PICKUP_READY else set()
    if current in PREPARATION_STATUSES:
        allowed.update({"preparando", PICKUP_READY})
    if current == PICKUP_READY:
        allowed.add("entregado")
    if next_status not in allowed:
        raise InvalidWebOrderTransition("Este cambio no está disponible para el estado actual del recojo.")
    return next_status, True
