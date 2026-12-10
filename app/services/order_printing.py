import time
from uuid import uuid4

from app.core.ws_manager import manager
from app.db.mongo import col_orders
from app.services.ticket_rules import ticket_types


async def claim_print(order_id, *, automatic, include_starters, ticket):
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
    if automatic:
        match.update({"printClaim": None, "printedAt": None})
    else:
        match["$or"] = [
            {"printClaim": None},
            {"printClaim.completed": True},
            {"printClaim.startedAt": {"$lt": now - 120}},
        ]
    claim = {"id": uuid4().hex, "tickets": tickets, "startedAt": now, "submitted": [], "completed": False}
    result = await orders.update_one(match, {"$set": {"printClaim": claim}})
    if result.modified_count:
        return {"id": claim["id"], "tickets": tickets}
    return None


async def mark_ticket_printed(order_id, claim_id, ticket):
    orders = col_orders()
    match = {"orderId": order_id, "printClaim.id": claim_id}
    order = await orders.find_one(match, {"printClaim": 1})
    if not order:
        return False
    claim = order["printClaim"]
    if ticket in claim["submitted"]:
        return True
    submitted = claim["submitted"] + [ticket]
    if submitted != claim["tickets"][:len(submitted)] or len(submitted) > len(claim["tickets"]):
        return False

    result = await orders.update_one(
        {**match, "printClaim.submitted": claim["submitted"]},
        {
            "$set": {
                "printedAt": time.time(),
                "printClaim.submitted": submitted,
                "printClaim.completed": submitted == claim["tickets"],
            },
            "$addToSet": {"printedTickets": ticket},
        },
    )
    if result.modified_count:
        await manager.broadcast({"type": "order_updated", "orderId": order_id})
        return True
    return bool(await orders.find_one({**match, "printClaim.submitted": ticket}, {"_id": 1}))
