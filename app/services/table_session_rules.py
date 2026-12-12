from decimal import Decimal
from app.services.menu_rates import table_checkout_at

BLOCKED_MESSAGE = "Este celular no puede pedir en esta mesa. Pide ayuda al personal."
RELEASABLE_STATUSES = ("confirmado", "servido")
BILLABLE_STATUSES = (*RELEASABLE_STATUSES, "finalizado")
ORDER_ACTIONS = {
    "accept": ("por_confirmar", "confirmado"),
    "reject": ("por_confirmar", "rechazado"),
    "reject_block": ("por_confirmar", "rechazado"),
    "serve": ("confirmado", "servido"),
    "void": ("confirmado", "anulado"),
}
TABLE_ORDER_STATUSES = frozenset(status for transition in ORDER_ACTIONS.values() for status in transition) | {"finalizado"}


class InvalidTableOrderTransition(ValueError):
    pass


def device_in(session, device_id):
    return next((device for device in (session or {}).get("devices", [])
                 if device["deviceId"] == device_id), None)


def decide_order(session, device_id, table_changed, *, has_orders=False):
    """Return the initial status and whether to approve the device automatically."""
    device = device_in(session, device_id)
    if device and device["status"] == "blocked":
        raise PermissionError(BLOCKED_MESSAGE)
    if table_changed:
        return "por_confirmar", False
    if not session:
        return "confirmado", True
    if device and device["status"] == "approved":
        return "confirmado", False
    if not has_orders and not any(item["status"] == "approved" or item.get("approvedBy") for item in session["devices"]):
        return "confirmado", True
    return "por_confirmar", False


def next_order_status(status, action, reason=None):
    transition = ORDER_ACTIONS.get(action)
    if not transition or status != transition[0]:
        raise InvalidTableOrderTransition("Esta acción no está disponible para el estado actual del pedido.")
    if action == "void" and not (reason or "").strip():
        raise InvalidTableOrderTransition("Indica el motivo de la anulación.")
    return transition[1]


def account_total(orders, at=None):
    total = Decimal(0)
    for order in orders:
        if order["status"] not in BILLABLE_STATUSES:
            continue
        payload = order["payload"] if at is None else table_checkout_at(order["payload"], at)
        total += Decimal(str(payload["totals"]["total"]))
    return float(total)
