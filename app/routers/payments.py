from fastapi import APIRouter, HTTPException
from app.schemas.payment import CulqiCreateOrderIn, CulqiCreateChargeIn
from app.services.payment_service import PaymentService

router = APIRouter(prefix="/api/payments/culqi", tags=["payments"])
svc = PaymentService()

@router.post("/order")
async def create_order(payload: CulqiCreateOrderIn):
    try:
        doc = await svc.create_demo_order(payload.model_dump())
        return {"ok": True, "order": {k: v for k, v in doc.items() if k != "_id"}}
    except NotImplementedError as e:
        raise HTTPException(status_code=501, detail=str(e))

@router.post("/charge")
async def create_charge(payload: CulqiCreateChargeIn):
    try:
        doc = await svc.create_demo_charge(payload.model_dump())
        return {"ok": True, "charge": {k: v for k, v in doc.items() if k != "_id"}}
    except NotImplementedError as e:
        raise HTTPException(status_code=501, detail=str(e))

@router.get("/order/{order_id}")
async def get_order(order_id: str):
    doc = await svc.get_demo_order(order_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Pay order not found")
    return {"ok": True, "order": doc}