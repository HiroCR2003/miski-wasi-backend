import time
import secrets
import asyncio
from app.db.mongo import col_orders, col_items, col_extras, col_menus
from app.models.order import build_order_doc
from app.services.email_service import EmailService
from app.core.ws_manager import manager

def new_order_id() -> str:
    return "ORD-" + secrets.token_hex(4).upper()

email_svc = EmailService()

class OrderService:
    async def create_order(self, payload: dict) -> dict:
        order_id = new_order_id()
        doc = build_order_doc(payload, order_id)
        doc["createdAt"] = doc.get("createdAt") or time.time()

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
            if menu_id and qty > 0:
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

        return {"success": True, "orderId": order_id}

    # Función para obtener un pedido (la usa tu router)
    async def get_order(self, order_id: str):
        return await col_orders().find_one({"orderId": order_id}, {"_id": 0})
        
    # ✅ NUEVO: Función para listar todos los pedidos (Para tu Dashboard)
    async def get_all_orders(self):
        # Ordenamos por fecha de creación, los más nuevos primero
        cursor = col_orders().find({}, {"_id": 0}).sort("createdAt", -1)
        return await cursor.to_list(length=1000)
        
    # ✅ MODIFICADO: Actualizar estado y devolver datos del cliente
    async def update_status(self, order_id: str, new_status: str) -> dict:
        # Primero buscamos el pedido para tener los datos del cliente
        order = await col_orders().find_one({"orderId": order_id})
        if not order:
            return None # Retorna None si no existe

        # Actualizamos en BD
        await col_orders().update_one(
            {"orderId": order_id},
            {"$set": {"status": new_status}}
        )
        
        # Extraemos los datos del cliente del payload original
        customer = order.get("payload", {}).get("customer", {})
        
        return {
            "email": customer.get("email"),
            "name": customer.get("firstName", "Cliente")
        }