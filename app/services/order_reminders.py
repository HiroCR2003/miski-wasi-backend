import asyncio
import logging
import time

from pymongo import ReturnDocument

from app.core.ws_manager import manager
from app.db.mongo import col_orders
from app.services.staff_push import notify_staff, table_notice

log = logging.getLogger(__name__)
REMIND_AFTER_SECONDS = 5 * 60
CHECK_EVERY_SECONDS = 30


async def remind_pending_orders(now):
    orders = col_orders()
    for _ in range(20):
        order = await orders.find_one_and_update(
            {
                "channel": "mesa", "status": "por_confirmar",
                "createdAt": {"$lte": now - REMIND_AFTER_SECONDS},
                "pendingReminderAt": {"$exists": False},
            },
            {"$set": {"pendingReminderAt": now}},
            projection={"_id": 0, "orderId": 1, "tableId": 1, "tableCode": 1},
            sort=[("createdAt", 1)],
            return_document=ReturnDocument.AFTER,
        )
        if order is None:
            return
        minutes = REMIND_AFTER_SECONDS // 60
        await asyncio.gather(
            manager.broadcast({"type": "order_pending_reminder", **order, "minutes": minutes}),
            notify_staff(table_notice(order, f"Hay un pedido pendiente desde hace al menos {minutes} minutos.")),
        )


async def periodic_order_reminders():
    while True:
        try:
            await remind_pending_orders(time.time())
        except Exception as error:
            log.warning("No se pudieron revisar los pedidos pendientes (%s).", type(error).__name__)
        await asyncio.sleep(CHECK_EVERY_SECONDS)
