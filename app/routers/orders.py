from fastapi import APIRouter, HTTPException, Header
from pydantic import BaseModel
from typing import Optional
import asyncio
from app.schemas.order import SubmitOrderIn
from app.services.order_service import OrderService
from app.services.email_service import EmailService # Importamos el servicio de correo
from app.core.config import settings # Para verificar el token
from fastapi import WebSocket, WebSocketDisconnect
from app.core.ws_manager import manager

router = APIRouter(prefix="/api", tags=["orders"])
svc = OrderService()
email_svc = EmailService()

# Función de seguridad
def require_admin(x_admin_token: Optional[str]) -> None:
    if not settings.ADMIN_TOKEN or x_admin_token != settings.ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")

class UpdateOrderStatusIn(BaseModel):
    status: str 

@router.post("/orders")
async def submit_order(payload: SubmitOrderIn):
    return await svc.create_order(payload.model_dump())

@router.get("/orders/{order_id}")
async def get_order(order_id: str):
    doc = await svc.get_order(order_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Order not found")
    return doc

# ✅ 1. NUEVA RUTA: Listar todos los pedidos (Solo Admin)
@router.get("/admin/orders")
async def get_all_orders(x_admin_token: Optional[str] = Header(default=None)):
    require_admin(x_admin_token)
    return await svc.get_all_orders()

# ✅ 3. RUTA PROTEGIDA: Cambiar estado
@router.patch("/admin/orders/{order_id}/status")
async def update_order_status(
    order_id: str, 
    payload: UpdateOrderStatusIn, 
    x_admin_token: Optional[str] = Header(default=None)
):
    require_admin(x_admin_token) # Protegemos la ruta
    
    # Llamamos al servicio. Ahora nos devuelve datos del cliente
    customer_data = await svc.update_status(order_id, payload.status)
    
    if not customer_data:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
        
    # ✅ 2. CORREO DE AVISO: Si hay email, disparamos la alerta asíncrona
    if customer_data["email"]:
        asyncio.create_task(
            email_svc.send_status_update(
                order_id, 
                customer_data["email"], 
                customer_data["name"], 
                payload.status
            )
        )
    
    return {"ok": True, "orderId": order_id, "newStatus": payload.status}

@router.websocket("/ws/admin/orders/stream")
async def websocket_orders_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # Mantiene la conexión abierta
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)