import time
import secrets
import asyncio
from datetime import datetime
from app.core.config import PRIVACY_POLICY_VERSION
from app.db.mongo import col_orders, col_items, col_extras, col_menus, col_staff
from app.db.table_workflow import table_sessions
from app.models.order import build_order_doc
from app.services.email_service import EmailService
from app.core.ws_manager import manager
from app.services.catalog_service import CatalogService
from app.services.delivery_availability import DeliveryPaused, delivery_enabled, get_free_delivery_minimum
from app.services.menu_hours import WEB_METHODS, carta_is_open
from app.services.menu_rates import LIMA
from app.services.pricing import PricingError, price_order
from app.services.table_session_rules import RELEASABLE_STATUSES, TABLE_ORDER_STATUSES, InvalidTableOrderTransition
from app.services.table_sessions import table_session_service
from app.services.ticket_rules import grouped_starters, ticket_types

def new_order_id(random_bytes=4) -> str:
    return "ORD-" + secrets.token_hex(random_bytes).upper()

email_svc = EmailService()
catalog_svc = CatalogService()


class OrderService:
    async def create_order(self, payload: dict) -> dict:
        at = time.time()
        method = payload.get("checkout", {}).get("deliveryMethod", "delivery")
        if method == "mesa":
            raise PricingError("Usa el código QR de la mesa para hacer este pedido.")
        menus, items, extras = await asyncio.gather(
            catalog_svc.get_menus(at=at), catalog_svc.get_items(at=at), catalog_svc.get_extras()
        )
        now = datetime.fromtimestamp(at, LIMA)
        if method == "delivery" and not await delivery_enabled(now.date().isoformat()):
            raise DeliveryPaused()
        if payload.get("cart") and method in WEB_METHODS and not carta_is_open(menus, method, now.strftime("%H:%M")):
            raise PricingError("La Carta no está disponible en el horario de la modalidad elegida.")
        minimum = await get_free_delivery_minimum() if method == "delivery" else None
        payload = price_order(payload, menus, items, extras, at=at, free_delivery_minimum=minimum)
        payload["checkout"].pop("expectedTotal", None)
        if method == "pickup":
            payload["createdAt"] = at
        order_id = new_order_id()
        doc = build_order_doc(payload, order_id)
        doc["createdAt"] = doc.get("createdAt") or time.time()
        doc["consentAcceptedAt"] = now.isoformat()
        doc["privacyPolicyVersion"] = PRIVACY_POLICY_VERSION

        # Guardamos en Mongo
        await col_orders().insert_one(doc)

        # ====== MÉTRICAS ======
        # 1) Items "a la carta" (payload.cart viene desde frontend como cartItems)
        for line in (payload.get("cart") or []):
            item_id = line.get("itemId")  
            qty = int(line.get("qty") or 0)
            if item_id and qty > 0:
                await col_items().update_one(
                    {"id": item_id},
                    {"$inc": {"stats.numRequests": qty}}
                )

            # extras dentro de la carta
            for ex in (line.get("extras") or []):
                ex_id = ex.get("id")
                if ex_id:
                    await col_extras().update_one(
                        {"id": ex_id},
                        {"$inc": {"stats.numRequests": qty}}
                    )

        # 2) Menús del día
        for m in (payload.get("cartMenus") or []):
            menu_id = m.get("menuId")
            qty = int(m.get("qty") or 0)
            if menu_id and qty > 0 and not m.get("singleCourse"):
                await col_menus().update_one(
                    {"id": menu_id},
                    {"$inc": {"stats.numOrders": qty}}
                )

            picks = (m.get("picks") or {})
            for k in ("entrada", "fondo", "bebida"):
                it_id = picks.get(k)
                if it_id:
                    await col_items().update_one(
                        {"id": it_id},
                        {"$inc": {"stats.numRequests": qty}}
                    )

            for ex in (m.get("extras") or []):
                ex_id = ex.get("id")
                if ex_id:
                    await col_extras().update_one(
                        {"id": ex_id},
                        {"$inc": {"stats.numRequests": qty}}
                    )

        # ====== ENVIAR CORREOS ======
        customer = payload.get("customer", {})
        customer_email = customer.get("email")
        customer_name = customer.get("firstName", "Cliente")
        totals = payload.get("totals", {})
        gran_total = totals.get("total", 0)

        if customer_email:
            # Enviamos el correo en segundo plano para no hacer esperar al cliente
            asyncio.create_task(
                email_svc.send_order_confirmation(order_id, customer_email, customer_name, gran_total)
            )

        # ====== AVISAR POR WEBSOCKET AL DASHBOARD ======
        # Extraemos los datos del cliente
        customer = payload.get("customer", {})
        checkout = payload.get("checkout", {})
        
        # Armamos el objeto con toda la información necesaria para la cocina
        ws_payload = {
            "orderId": order_id,
            "customerName": f"{customer.get('firstName', '')} {customer.get('lastName', '')}".strip() or "Cliente",
            "customerPhone": customer.get("phone", ""),
            "customerEmail": customer.get("email", ""),
            "total": gran_total,
            "cartMenus": payload.get("cartMenus", []),
            "cartItems": payload.get("cart", []),
            "deliveryMethod": checkout.get("deliveryMethod"),
            "address": checkout.get("address", ""),
            "coordinates": checkout.get("coordinates", {})
        }
        
        asyncio.create_task(manager.broadcast_new_order(ws_payload))

        return {"success": True, "orderId": order_id, "total": gran_total}

    # Función para obtener un pedido (la usa tu router)
    async def get_order(self, order_id: str):
        return await col_orders().find_one(
            {"orderId": order_id, "channel": {"$ne": "mesa"}},
            {"_id": 0, "printClaim": 0, "printedAt": 0, "printedTickets": 0, "printClaims": 0},
        )
        
    # ✅ NUEVO: Función para listar todos los pedidos (Para tu Dashboard)
    async def get_all_orders(self, *, pc_id=None):
        # Ordenamos por fecha de creación, los más nuevos primero
        cursor = col_orders().find(
            {}, {"_id": 0, "tableFingerprint": 0, "workflowVersion": 0, "printClaim.id": 0}
        ).sort("createdAt", -1)
        orders = await cursor.to_list(length=1000)
        table_orders = [order for order in orders if order.get("channel") == "mesa"]
        session_ids = {order["sessionId"] for order in table_orders if order.get("sessionId")
                       and (order["status"] in RELEASABLE_STATUSES or (order.get("deviceId") and not order.get("deviceLabel")))}
        staff_ids = {order["takenBy"] for order in table_orders
                     if order.get("takenBy") and not order.get("takenByName")}
        sessions = {
            row["id"]: row async for row in table_sessions().find(
                {"id": {"$in": list(session_ids)}}, {"id": 1, "devices": 1, "status": 1, "closedAt": 1}
            )
        } if session_ids else {}
        staff = {
            row["id"]: row["name"]
            async for row in col_staff().find({"id": {"$in": list(staff_ids)}}, {"id": 1, "name": 1})
        } if staff_ids else {}
        for order in table_orders:
            session = sessions.get(order.get("sessionId"), {})
            if session.get("status") == "closed" and order["status"] in RELEASABLE_STATUSES:
                order.update(status="finalizado", finalizedAt=session.get("closedAt"))
            if not order.get("deviceLabel"):
                order["deviceLabel"] = next((device["label"] for device in session.get("devices", [])
                                             if device["deviceId"] == order.get("deviceId")), None)
            if not order.get("takenByName"):
                order["takenByName"] = staff.get(order.get("takenBy"))
            order["ticketStarters"] = grouped_starters(order)
        for order in orders:
            stations = order.pop("printClaims", {})
            legacy_print = bool(order.get("printClaim") or order.get("printedAt"))
            if pc_id is not None:
                station = stations.get(pc_id.hex, {})
                claim = station.get("claim")
                order["printClaim"] = {"completed": claim["completed"]} if claim else None
                order["printedAt"] = station.get("printedAt")
                order["printedTickets"] = station.get("printedTickets", [])
            order["printableTickets"] = ticket_types(order)
            order["autoPrintEligible"] = bool(ticket_types(order, automatic=True)) and not legacy_print
        return orders
        
    # ✅ MODIFICADO: Actualizar estado y devolver datos del cliente
    async def update_status(self, order_id: str, new_status: str, actor) -> dict:
        # Primero buscamos el pedido para tener los datos del cliente
        order = await col_orders().find_one({"orderId": order_id})
        if not order:
            return None # Retorna None si no existe

        if order.get("channel") == "mesa":
            action = {"confirmado": "accept", "rechazado": "reject", "servido": "serve"}.get(new_status)
            if not action:
                raise InvalidTableOrderTransition("Solo puedes confirmar, rechazar o servir un pedido de mesa.")
            await table_session_service.change_order(order["tableId"], order_id, action, actor)
            return {"email": None}

        if new_status in TABLE_ORDER_STATUSES:
            raise InvalidTableOrderTransition("Este estado es exclusivo de los pedidos de mesa.")

        previous = await col_orders().find_one_and_update(
            {"orderId": order_id, "channel": {"$ne": "mesa"}},
            {"$set": {"status": new_status}},
        )
        if not previous:
            return None
        if new_status == "cancelado" and previous.get("status") in (None, "created", "preparando"):
            asyncio.create_task(manager.broadcast({
                "type": "order_updated", "orderId": order_id, "status": new_status, "fromKitchen": True,
                "deliveryMethod": previous.get("payload", {}).get("checkout", {}).get("deliveryMethod"),
            }))
        
        # Extraemos los datos del cliente del payload original
        customer = previous.get("payload", {}).get("customer", {})
        
        return {
            "email": customer.get("email"),
            "name": customer.get("firstName", "Cliente")
        }
