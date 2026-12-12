"""Ticket selection shared by automatic and manual printing."""

NO_ENTRY = {"", "sin entrada", "sin-entrada", "sin_entrada"}


def grouped_starters(order):
    grouped = {}
    for line in (order.get("payload") or {}).get("cartMenus") or []:
        entry_id = (line.get("picks") or {}).get("entrada") or ""
        name = (line.get("pickNames") or {}).get("entrada") or entry_id
        qty = line.get("qty")
        if name.strip().lower() in NO_ENTRY or type(qty) is not int or qty < 1:
            continue
        note = line.get("note") or ""
        key = (entry_id or name.casefold(), note)
        entry = grouped.setdefault(key, {"name": name, "qty": 0})
        if note:
            entry["note"] = note
        entry["qty"] += qty
        if entry["name"] == entry_id:
            entry["name"] = name
    return list(grouped.values())


def ticket_types(order, *, include_starters=True, automatic=False):
    status = order.get("status")
    if order.get("channel") == "mesa":
        allowed = ("confirmado",) if automatic else ("confirmado", "servido", "finalizado")
        if status not in allowed:
            return []
        return ["kitchen", "starters"] if include_starters and grouped_starters(order) else ["kitchen"]
    if status in {"rechazado", "anulado", "cancelado", "por_confirmar"}:
        return []
    if automatic and status not in {None, "created", "preparando"}:
        return []
    return ["kitchen"]
