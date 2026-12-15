import time
from collections import defaultdict
from decimal import Decimal
from uuid import uuid4

from app.db.mongo import col_orders, col_tables
from app.db.table_workflow import TableWorkflow, table_sessions, table_workflows
from app.services.table_order_rules import DUPLICATE_MESSAGE, DUPLICATE_WINDOW, DuplicateTableOrder
from app.services.menu_rates import table_checkout_at
from app.services.table_session_rules import (
    BILLABLE_STATUSES,
    BLOCKED_MESSAGE,
    InvalidTableOrderTransition,
    RELEASABLE_STATUSES,
    account_total,
    decide_order,
    device_in,
    next_order_status,
)

AUTO = {"staffId": "auto", "name": "Sistema"}
TABLE_FIELDS = {"_id": 0, "id": 1, "code": 1, "name": 1, "zone": 1, "sortOrder": 1}
SESSION_FIELDS = {"_id": 0, "workflowVersion": 0}
ORDER_FIELDS = {"_id": 0, "tableFingerprint": 0, "workflowVersion": 0, "printClaims": 0}


def open_session(table_id, actor, now):
    return {
        "id": str(uuid4()), "tableId": table_id, "status": "open",
        "openedAt": now, "openedBy": actor["staffId"], "closedAt": None, "closedBy": None,
        "paid": False, "paymentNote": None, "billRequestedAt": None, "devices": [],
    }


def event(action, table_id, session, actor, now, **details):
    return {
        "action": action, "tableId": table_id, "sessionId": session["id"] if session else None,
        "staffId": actor["staffId"], "staffName": actor["name"], "createdAt": now,
        **details,
    }


def set_device(session, device_id, status, actor, now, customer_name=None, first_seen_at=None):
    device = device_in(session, device_id)
    if device is None:
        used = {item["label"] for item in session["devices"]}
        number = 1 if status == "approved" else 2
        while f"Celular {number}" in used:
            number += 1
        device = {
            "deviceId": device_id, "label": f"Celular {number}", "customerName": None,
            "approvedBy": None, "firstSeenAt": first_seen_at if first_seen_at is not None else now,
        }
        session["devices"].append(device)
    if status == "approved" and not device["approvedBy"]:
        if not any(item["approvedBy"] for item in session["devices"]):
            device["label"] = "Celular 1"
        device["approvedBy"] = actor["staffId"]
    elif status == "approved" and device["status"] != "approved":
        device["approvedBy"] = actor["staffId"]
    device.update(status=status, customerName=customer_name or device["customerName"])
    return device


def table_order_summary(order):
    payload = order["payload"]
    return {
        **{key: order[key] for key in ("orderId", "status", "tableCode", "createdAt")},
        "total": payload["totals"]["total"], "cartMenus": payload["cartMenus"],
        "cart": payload["cart"], "note": payload.get("note"),
    }


def order_message(order, kind):
    if kind == "order_updated":
        return {
            "type": kind, "orderId": order["orderId"], "status": order["status"],
            "tableId": order["tableId"], "tableCode": order["tableCode"], "channel": "mesa",
        }
    return {
        "type": kind, **table_order_summary(order), "channel": "mesa", "deliveryMethod": "mesa",
        **{key: order.get(key) for key in (
            "tableId", "zone", "scannedTableCode", "tableChanged", "customerName", "sessionId",
        )},
        "cartItems": order["payload"]["cart"],
    }


def table_overview(table, session, orders, now):
    pending = sum(order["status"] == "por_confirmar" for order in orders)
    active = [order for order in orders if order["status"] in RELEASABLE_STATUSES]
    occupied = bool(pending or active or (session and any(order["status"] == "anulado" for order in orders)))
    since = session["openedAt"] if session else min(
        (order.get("createdAt") or now for order in orders
         if order["status"] in (*RELEASABLE_STATUSES, "por_confirmar")),
        default=now,
    )
    return {
        **table, "status": "ocupada" if occupied else "abierta", "occupied": occupied, "tableOpen": bool(session),
        "pendingCount": pending, "orderCount": pending + len(active), "total": account_total(active, now),
        "minutesOpen": max(0, int((now - since) // 60)) if occupied else None,
    }


class TableSessions:
    def __init__(self):
        self.workflow = TableWorkflow()

    @staticmethod
    async def active_table(table_id):
        table = await col_tables().find_one({"id": table_id, "active": True}, TABLE_FIELDS)
        if not table:
            raise LookupError("Mesa no disponible.")
        return table

    @staticmethod
    async def current(table_id):
        return await table_sessions().find_one({"tableId": table_id, "status": "open"}, SESSION_FIELDS)

    @staticmethod
    async def visible_orders(table_ids, session_ids, projection=ORDER_FIELDS):
        return await col_orders().find({
            "channel": "mesa", "tableId": {"$in": table_ids},
            "$or": [
                {"status": "por_confirmar"},
                {"sessionId": {"$in": session_ids}},
                {"status": {"$in": list(RELEASABLE_STATUSES)}, "sessionId": None},
            ],
        }, projection).sort("createdAt", 1).to_list(length=None)

    async def list(self):
        await self.workflow.ensure_indexes()
        tables = await col_tables().find({"active": True}, TABLE_FIELDS).sort(
            [("zone", 1), ("sortOrder", 1), ("code", 1)]
        ).to_list(length=None)
        table_ids = [table["id"] for table in tables]
        in_progress = table_workflows().find({"_id": {"$in": table_ids}, "operation": {"$exists": True}})
        async for row in in_progress:
            await self.workflow.apply(row)
        sessions = await table_sessions().find(
            {"tableId": {"$in": table_ids}, "status": "open"}, SESSION_FIELDS
        ).to_list(length=None)
        by_table = {session["tableId"]: session for session in sessions}
        orders_by_table = defaultdict(list)
        for order in await self.visible_orders(table_ids, [session["id"] for session in sessions], {
            "_id": 0, "orderId": 1, "tableId": 1, "sessionId": 1, "status": 1, "createdAt": 1,
            "payload.totals": 1, "payload.cartMenus": 1,
        }):
            orders_by_table[order["tableId"]].append(order)
        now = time.time()
        plan = []
        for table in tables:
            table_id = table["id"]
            session = by_table.get(table_id)
            orders = orders_by_table[table_id]
            overview = table_overview(table, session, orders, now)
            overview["release"] = {
                "sessionId": session["id"] if session else None,
                "orderIds": [order["orderId"] for order in orders if order["status"] in RELEASABLE_STATUSES],
            }
            plan.append(overview)
        return plan

    async def detail(self, table):
        table_id = table["id"]

        async def plan():
            session = await self.current(table_id)
            orders = await self.visible_orders([table_id], [session["id"]] if session else [])
            now = time.time()
            return {
                **table_overview(table, session, orders, now),
                "session": session, "orders": [
                    {**order, "payload": table_checkout_at(order["payload"], now)} for order in orders
                ],
            }, None

        return await self.workflow.run(table_id, plan)

    async def release(self, table_id, actor, *, session_id, order_ids):
        async def plan():
            session = await self.current(table_id)
            current_id = session["id"] if session else None
            if session_id != current_id:
                raise InvalidTableOrderTransition("La ocupación de la mesa cambió. Revisa los pedidos antes de liberarla.")
            orders = await self.visible_orders([table_id], [current_id] if current_id else [])
            if any(order["status"] == "por_confirmar" for order in orders):
                raise InvalidTableOrderTransition("Resuelve los pedidos por confirmar antes de liberar la mesa.")
            active = [order for order in orders if order["status"] in RELEASABLE_STATUSES]
            if set(order_ids) != {order["orderId"] for order in active}:
                raise InvalidTableOrderTransition("Los pedidos de la mesa cambiaron. Revísalos antes de liberarla.")
            if not session and not active:
                raise InvalidTableOrderTransition("La mesa ya está abierta.")

            now = time.time()
            if session:
                session.update(status="closed", closedAt=now, closedBy=actor["staffId"])
            changes, messages = [], []
            for order in active:
                fields = {"status": "finalizado", "finalizedAt": now, "payload": table_checkout_at(order["payload"], now)}
                changes.append({"orderId": order["orderId"], "from": order["status"], "fields": fields})
                messages.append(order_message({**order, **fields}, "order_updated"))
            return {"status": "abierta", "orderIds": [order["orderId"] for order in active]}, {
                "session": session, "events": [event("release", table_id, session, actor, now)],
                "orderChanges": changes, "messages": messages,
            }

        return await self.workflow.run(table_id, plan)

    async def open(self, table_id, actor):
        async def plan():
            if await self.current(table_id):
                raise InvalidTableOrderTransition("La mesa ya está abierta.")
            now = time.time()
            session = open_session(table_id, actor, now)
            return session, {
                "session": session, "newSession": True,
                "events": [event("open", table_id, session, actor, now)],
            }

        return await self.workflow.run(table_id, plan)

    async def check_blocked(self, table_id, device_id):
        await self.workflow.settle(table_id)
        device = device_in(await self.current(table_id), device_id)
        if device and device["status"] == "blocked":
            raise PermissionError(BLOCKED_MESSAGE)

    async def create_order(self, order, actor=None, *, confirm_duplicate=False):
        table_id = order["tableId"]

        async def plan():
            session = await self.current(table_id)
            now = time.time()
            events = []
            operation = {"events": events}
            if actor:
                status, approve = "confirmado", False
                if not session:
                    session = open_session(table_id, actor, now)
                    operation.update(session=session, newSession=True)
                    events.append(event("open", table_id, session, actor, now))
            else:
                status, approve = decide_order(session, order["deviceId"], order["tableChanged"])
                if approve and session and await col_orders().find_one({
                    "channel": "mesa", "tableId": table_id, "sessionId": session["id"],
                }, {"_id": 1}):
                    status, approve = decide_order(
                        session, order["deviceId"], order["tableChanged"], has_orders=True
                    )
                if not confirm_duplicate and await col_orders().find_one({
                    "channel": "mesa", "tableId": table_id, "deviceId": order["deviceId"],
                    "tableFingerprint": order["tableFingerprint"],
                    "createdAt": {"$gt": now - DUPLICATE_WINDOW},
                    "$or": [
                        {"status": "por_confirmar"},
                        {"sessionId": session["id"]} if session else {"status": "rechazado", "sessionId": None},
                    ],
                }, {"_id": 1}):
                    raise DuplicateTableOrder(DUPLICATE_MESSAGE)
                if approve:
                    if not session:
                        session = open_session(table_id, AUTO, now)
                        operation["newSession"] = True
                        events.append(event("open", table_id, session, AUTO, now))
                    set_device(session, order["deviceId"], "approved", AUTO, now, order["customerName"])
                    operation["session"] = session
                    events.append(event("approve", table_id, session, AUTO, now, deviceId=order["deviceId"]))
                elif status == "confirmado" and order["customerName"]:
                    device = device_in(session, order["deviceId"])
                    if device["customerName"] != order["customerName"]:
                        device["customerName"] = order["customerName"]
                        operation["session"] = session
            saved = {**order, "status": status, "createdAt": now}
            if status == "confirmado":
                saved["sessionId"] = session["id"]
                saved["confirmedAt"] = now
                device = device_in(session, order.get("deviceId"))
                if device:
                    saved["deviceLabel"] = device["label"]
                if actor:
                    saved["takenBy"] = actor["staffId"]
                    saved["takenByName"] = actor["name"]
                events.append(event("take_order" if actor else "accept", table_id, session, actor or AUTO, now,
                                    orderId=order["orderId"], deviceId=order.get("deviceId")))
            operation.update(newOrder=saved, messages=[order_message(saved, "order_created")])
            return table_order_summary(saved), operation

        return await self.workflow.run(table_id, plan)

    async def change_order(self, table_id, order_id, action, actor, reason=None):
        async def plan():
            order = await col_orders().find_one(
                {"orderId": order_id, "tableId": table_id, "channel": "mesa"}, ORDER_FIELDS
            )
            if not order:
                raise LookupError("Pedido no encontrado.")
            status = next_order_status(order["status"], action, reason)
            session = await self.current(table_id)
            if order.get("sessionId") and (not session or order["sessionId"] != session["id"]):
                raise InvalidTableOrderTransition("La sesión de este pedido ya se cerró.")
            now = time.time()
            events = []
            operation = {"events": events}
            device_id = order.get("deviceId")
            device = device_in(session, device_id)
            if action == "accept" and device and device["status"] == "blocked":
                raise InvalidTableOrderTransition("Desbloquea el celular antes de aceptar el pedido.")
            if not session and action in ("accept", "reject_block", "serve"):
                session = open_session(table_id, actor, now)
                operation.update(session=session, newSession=True)
                events.append(event("open", table_id, session, actor, now))
            if device_id and action in ("accept", "reject_block"):
                device_status = "blocked" if action == "reject_block" else "approved"
                set_device(session, device_id, device_status, actor, now, order.get("customerName"), order["createdAt"])
                operation["session"] = session
                events.append(event("block" if action == "reject_block" else "approve",
                                    table_id, session, actor, now, deviceId=device_id))
            changes = {"status": status}
            if action == "accept":
                changes["confirmedAt"] = now
                if device_id:
                    changes["deviceLabel"] = device_in(session, device_id)["label"]
            if session:
                changes["sessionId"] = session["id"]
            if action == "void":
                changes["voidReason"] = reason.strip()
            updated_order = {**order, **changes}
            events.append(event("reject" if action == "reject_block" else action, table_id, session, actor, now,
                                orderId=order_id, reason=reason, deviceId=device_id))
            operation.update(
                orderChanges=[{"orderId": order_id, "from": order["status"], "fields": changes}],
                messages=[order_message(updated_order, "order_updated")],
            )
            return table_order_summary(updated_order), operation

        return await self.workflow.run(table_id, plan)

    async def change_device(self, table_id, device_id, status, actor):
        async def plan():
            session = await self.current(table_id)
            device = device_in(session, device_id)
            if not device:
                raise InvalidTableOrderTransition("El celular no pertenece a la sesión abierta.")
            if device["status"] == status:
                raise InvalidTableOrderTransition("El celular ya tiene ese estado.")
            now = time.time()
            set_device(session, device_id, status, actor, now)
            return device, {"session": session, "events": [
                event("block" if status == "blocked" else "approve", table_id, session, actor, now, deviceId=device_id),
            ]}

        return await self.workflow.run(table_id, plan)

    async def close(self, table_id, actor, *, paid, payment_note=None, reason=None, expected_total=None):
        async def plan():
            session = await self.current(table_id)
            if not session:
                raise InvalidTableOrderTransition("La mesa ya está cerrada.")
            orders = await self.visible_orders([table_id], [session["id"]])
            pending = [order for order in orders if order["status"] == "por_confirmar"]
            if paid and pending:
                raise InvalidTableOrderTransition("Resuelve los pedidos por confirmar antes de cobrar.")
            now = time.time()
            session_orders = [order for order in orders if order.get("sessionId") == session["id"]]
            total = account_total(session_orders, now)
            if paid and expected_total is not None:
                shown, actual = (round(Decimal(str(amount)), 2) for amount in (expected_total, total))
                if shown != actual:
                    raise InvalidTableOrderTransition("La cuenta cambió. Revisa el nuevo total y vuelve a confirmar.")
            session.update(status="closed", closedAt=now, closedBy=actor["staffId"],
                           paid=paid, paymentNote=payment_note)
            events = [event("close", table_id, session, actor, now, reason=reason, paid=paid)]
            changes, messages = [], []
            if paid:
                session["paidTotal"] = total
                events.insert(0, event("charge", table_id, session, actor, now, total=total, paymentNote=payment_note))
                for order in session_orders:
                    if order["status"] not in BILLABLE_STATUSES:
                        continue
                    payload = table_checkout_at(order["payload"], now)
                    if payload != order["payload"]:
                        changes.append({"orderId": order["orderId"], "from": order["status"], "fields": {"payload": payload}})
                        messages.append(order_message(order, "order_updated"))
            for order in pending:
                fields = {"status": "rechazado", "sessionId": session["id"]}
                changes.append({"orderId": order["orderId"], "from": "por_confirmar", "fields": fields})
                messages.append(order_message({**order, **fields}, "order_updated"))
                events.append(event("reject", table_id, session, actor, now, orderId=order["orderId"], reason=reason))
            return {"session": session, "total": total}, {
                "session": session, "events": events, "orderChanges": changes, "messages": messages,
            }

        return await self.workflow.run(table_id, plan)

    async def public_status(self, table_id, device_id):
        async def plan():
            session = await self.current(table_id)
            device = device_in(session, device_id)
            status = device["status"] if device else "none"
            if not device and await col_orders().find_one({
                "channel": "mesa", "tableId": table_id, "deviceId": device_id, "status": "por_confirmar",
            }, {"_id": 1}):
                status = "pending"
            return ({
                "tableOpen": bool(session), "deviceStatus": status,
                "deviceLabel": device["label"] if device else None,
                "billRequested": bool(session and session["billRequestedAt"] is not None),
            }, session["id"] if session else None), None

        return await self.workflow.run(table_id, plan)

    async def request_bill(self, table_id, device_id):
        async def plan():
            session = await self.current(table_id)
            device = device_in(session, device_id)
            if not device or device["status"] != "approved":
                raise PermissionError(BLOCKED_MESSAGE if device else "Tu celular debe estar aprobado para pedir la cuenta.")
            if session["billRequestedAt"] is not None:
                return {"billRequested": True}, None
            now = time.time()
            session["billRequestedAt"] = now
            return {"billRequested": True}, {"session": session, "events": [
                event("bill_requested", table_id, session, AUTO, now, deviceId=device_id),
            ]}

        return await self.workflow.run(table_id, plan)

    async def receipt(self, order):
        at = time.time()
        closed = order["status"] == "finalizado"
        if closed:
            at = order.get("finalizedAt") or at
        elif order.get("sessionId"):
            session = await table_sessions().find_one({"id": order["sessionId"]}, {"status": 1, "closedAt": 1})
            closed = bool(session and session["status"] == "closed")
            if closed:
                at = session.get("closedAt") or at
        status = "finalizado" if closed and order["status"] in RELEASABLE_STATUSES else order["status"]
        priced = {**order, "status": status, "payload": table_checkout_at(order["payload"], at)}
        return {**table_order_summary(priced), "sessionClosed": closed}


table_session_service = TableSessions()
