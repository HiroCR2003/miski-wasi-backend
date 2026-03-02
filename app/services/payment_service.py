from app.core.config import settings
from app.db.mongo import col_pay_orders, col_pay_charges
from app.models.payment import build_demo_pay_order, build_demo_charge

class PaymentService:
    async def create_demo_order(self, payload: dict):
        if settings.PAYMENTS_MODE != "demo":
            raise NotImplementedError("Payments real mode not implemented")

        doc = build_demo_pay_order(payload)
        await col_pay_orders().insert_one(doc)
        return doc

    async def create_demo_charge(self, payload: dict):
        if settings.PAYMENTS_MODE != "demo":
            raise NotImplementedError("Payments real mode not implemented")

        doc = build_demo_charge(payload)
        await col_pay_charges().insert_one(doc)

        # si metadata trae order_id, marcamos paid
        meta = payload.get("metadata") or {}
        order_id = meta.get("order_id")
        if order_id:
            await col_pay_orders().update_one({"id": order_id}, {"$set": {"state": "paid"}})

        return doc

    async def get_demo_order(self, order_id: str):
        return await col_pay_orders().find_one({"id": order_id}, {"_id": 0})