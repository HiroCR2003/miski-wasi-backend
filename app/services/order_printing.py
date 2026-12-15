import time
from uuid import uuid4

from app.core.ws_manager import manager
from app.db.mongo import col_orders
from app.services.ticket_rules import ticket_types


def print_fields(pc_id):
    if pc_id is None:
        return "printClaim", "printedAt", "printedTickets"
    station = f"printClaims.{pc_id.hex}"
    return f"{station}.claim", f"{station}.printedAt", f"{station}.printedTickets"


async def claim_print(order_id, *, automatic, include_starters, ticket, pc_id=None):
    orders = col_orders()
    order = await orders.find_one({"orderId": order_id})
    if not order:
        return None

    now = time.time()
    tickets = ticket_types(order, include_starters=include_starters, automatic=automatic)
    if ticket:
        tickets = [ticket] if ticket in tickets else []
    if not tickets:
        return None

    match = {"_id": order["_id"], "status": order.get("status")}
    claim_field, printed_at, _ = print_fields(pc_id)
    if automatic or (pc_id is not None and ticket is None):
        match.update({claim_field: None, printed_at: None})
        if automatic:
            if pc_id is None:
                match["printClaims"] = {"$exists": False}
            else:
                # A legacy reservation has no station to attribute it to.
                match.update({"printClaim": None, "printedAt": None})
    else:
        match["$or"] = [
            {claim_field: None},
            {f"{claim_field}.completed": True},
            {f"{claim_field}.startedAt": {"$lt": now - 120}},
        ]
    claim = {"id": uuid4().hex, "tickets": tickets, "startedAt": now, "submitted": [], "completed": False}
    result = await orders.update_one(match, {"$set": {claim_field: claim}})
    if result.modified_count:
        return {"id": claim["id"], "tickets": tickets}
    return None


async def mark_ticket_printed(order_id, claim_id, ticket, *, pc_id=None):
    orders = col_orders()
    claim_field, printed_at, printed_tickets = print_fields(pc_id)
    submitted_field = f"{claim_field}.submitted"
    match = {"orderId": order_id, f"{claim_field}.id": claim_id}
    order = await orders.find_one(match, {claim_field: 1})
    if not order:
        return False
    claim = order["printClaim"] if pc_id is None else order["printClaims"][pc_id.hex]["claim"]
    if ticket in claim["submitted"]:
        return True
    submitted = claim["submitted"] + [ticket]
    if submitted != claim["tickets"][:len(submitted)] or len(submitted) > len(claim["tickets"]):
        return False

    result = await orders.update_one(
        {**match, submitted_field: claim["submitted"]},
        {
            "$set": {
                printed_at: time.time(),
                submitted_field: submitted,
                f"{claim_field}.completed": submitted == claim["tickets"],
            },
            "$addToSet": {printed_tickets: ticket},
        },
    )
    if result.modified_count:
        await manager.broadcast({"type": "order_updated", "orderId": order_id})
        return True
    return bool(await orders.find_one({**match, submitted_field: ticket}, {"_id": 1}))
