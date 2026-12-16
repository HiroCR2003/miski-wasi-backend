import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import UUID4, BaseModel, Field

from app.core.admin_auth import ORDER_ROLES, get_session, require_role, staff_actor
from app.core.cors import allowed_origins
from app.core.ws_manager import manager
from app.schemas.order import SubmitOrderIn, SubmitOrderOut
from app.services.delivery_availability import DeliveryPaused
from app.services.email_service import EmailService
from app.services.order_service import OrderService
from app.services.order_status import InvalidWebOrderTransition
from app.services.order_printing import claim_print, mark_ticket_printed
from app.services.pricing import PriceChanged, PricingError
from app.services.table_session_rules import InvalidTableOrderTransition

router = APIRouter(prefix="/api", tags=["orders"])
svc = OrderService()
email_svc = EmailService()

order_access = Depends(require_role(*ORDER_ROLES))
print_access = Depends(require_role("admin"))


class ClaimPrintIn(BaseModel):
    pcId: UUID4 | None = None
    automatic: bool = False
    includeStarters: bool = True
    ticket: Literal["kitchen", "starters"] | None = None


@router.post("/admin/orders/{order_id}/print-claim", dependencies=[print_access])
async def claim_order_print(order_id: str, payload: ClaimPrintIn):
    claim = await claim_print(
        order_id, automatic=payload.automatic, include_starters=payload.includeStarters,
        ticket=payload.ticket, pc_id=payload.pcId,
    )
    if claim is None:
        raise HTTPException(status_code=409, detail="El pedido no está disponible para impresión.")
    return claim


@router.patch("/admin/orders/{order_id}/printed/{claim_id}/{ticket}", dependencies=[print_access])
async def mark_order_printed(
    order_id: str, claim_id: str, ticket: Literal["kitchen", "starters"], pcId: UUID4 | None = None,
):
    if not await mark_ticket_printed(order_id, claim_id, ticket, pc_id=pcId):
        raise HTTPException(status_code=409, detail="La reserva de impresión cambió.")
    return {"ok": True}

class UpdateOrderStatusIn(BaseModel):
    status: str = Field(description="Usa listo_recojo para recojo en local y en_camino para envíos.")

@router.post("/orders", response_model=SubmitOrderOut)
async def submit_order(payload: SubmitOrderIn):
    try:
        return await svc.create_order(payload.model_dump())
    except DeliveryPaused as exc:
        raise HTTPException(status_code=409, detail={"code": "delivery_paused", "message": str(exc)}) from exc
    except PriceChanged as exc:
        raise HTTPException(status_code=409, detail={
            "code": "price_changed", "total": exc.total, "subtotal": exc.subtotal,
            "deliveryFee": exc.delivery_fee, "freeDeliveryMinimum": exc.free_delivery_minimum,
            "message": str(exc),
        }) from exc
    except PricingError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

@router.get("/orders/{order_id}")
async def get_order(order_id: str):
    doc = await svc.get_order(order_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Order not found")
    return doc

@router.get("/admin/orders", dependencies=[order_access])
async def get_all_orders(pcId: UUID4 | None = None):
    return await svc.get_all_orders(pc_id=pcId)

@router.patch("/admin/orders/{order_id}/status")
async def update_order_status(
    order_id: str, 
    payload: UpdateOrderStatusIn,
    session: dict = order_access,
):
    # Llamamos al servicio. Ahora nos devuelve datos del cliente
    try:
        customer_data = await svc.update_status(order_id, payload.status, staff_actor(session))
    except (InvalidTableOrderTransition, InvalidWebOrderTransition) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    
    if not customer_data:
        raise HTTPException(status_code=404, detail="Pedido no encontrado")
        
    # ✅ 2. CORREO DE AVISO: Si hay email, disparamos la alerta asíncrona
    if customer_data["email"]:
        asyncio.create_task(
            email_svc.send_status_update(
                order_id, 
                customer_data["email"], 
                customer_data["name"], 
                customer_data["status"],
                pickup=customer_data.get("pickup", False),
            )
        )
    
    return {"ok": True, "orderId": order_id, "newStatus": customer_data["status"]}

@router.websocket("/ws/admin/orders/stream")
async def websocket_orders_endpoint(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    if origin is not None and origin not in allowed_origins():
        await websocket.close(code=1008)
        return
    token = websocket.query_params.get("token")
    session = await get_session(token)
    if not session or session["role"] not in ORDER_ROLES:
        # A close before accept is an HTTP 403 in ASGI.
        await websocket.accept()
        await websocket.close(code=1008)
        return

    await manager.connect(websocket, token)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=30)
            except TimeoutError:
                pass
            if not await manager.authorize(websocket, token):
                return
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(websocket)
