import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.db import table_workflow
from app.services import order_reminders, order_service
from app.services.email_service import EmailService, settings
from app.services.staff_push import order_notice


class OrderAlertsTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_receives_order_alert_without_customer_email(self):
        service = EmailService()
        with patch.object(service, "send_email_sync") as send:
            await service.send_order_confirmation("ORD-TEST", "", "Ana", 15)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0], settings.ADMIN_NOTIFY_EMAIL)
        self.assertIn("Cliente: Ana", send.call_args.args[2])

    async def test_reminder_claims_an_overdue_pending_order_only_once(self):
        order = {"orderId": "A", "tableId": "table", "tableCode": "1"}
        claim = AsyncMock(side_effect=[order, None, None])
        with (patch.object(order_reminders, "col_orders", return_value=Mock(find_one_and_update=claim)),
              patch.object(order_reminders.manager, "broadcast", AsyncMock()) as broadcast,
              patch.object(order_reminders, "notify_staff", AsyncMock()) as push):
            await order_reminders.remind_pending_orders(1000)
            await order_reminders.remind_pending_orders(1030)
        query, update = claim.await_args_list[0].args
        self.assertEqual(query["status"], "por_confirmar")
        self.assertEqual(query["createdAt"], {"$lte": 700})
        self.assertEqual(query["pendingReminderAt"], {"$exists": False})
        self.assertEqual(update, {"$set": {"pendingReminderAt": 1000}})
        broadcast.assert_awaited_once_with({"type": "order_pending_reminder", **order, "minutes": 5})
        self.assertEqual(push.await_args.args[0]["tag"], "order-A")
        push.assert_awaited_once()

    async def test_voided_table_order_pushes_a_notice_and_acceptance_does_not_repeat_it(self):
        update = {"type": "order_updated", "orderId": "A", "tableId": "table", "tableCode": "1", "channel": "mesa"}
        with (patch.object(table_workflow.manager, "broadcast", AsyncMock()),
              patch.object(table_workflow, "notify_staff", AsyncMock()) as push):
            await table_workflow.TableWorkflow.broadcast("table", [{**update, "status": "confirmado"}])
            await table_workflow.TableWorkflow.broadcast("table", [{**update, "status": "anulado"}])
            await asyncio.sleep(0)
        self.assertEqual(push.await_args.args[0]["tag"], "order-A")
        push.assert_awaited_once()
        self.assertIsNone(order_notice({**update, "status": "confirmado"}))
        self.assertEqual(order_notice({**update, "status": "confirmado", "deviceId": "phone"})["tag"], "order-A")

    async def test_cancelling_a_delivery_in_kitchen_broadcasts_once(self):
        order = {"orderId": "W", "status": "preparando", "payload": {"checkout": {"deliveryMethod": "delivery"}}}
        service = order_service.OrderService()
        collection = Mock(find_one=AsyncMock(return_value=order),
                          find_one_and_update=AsyncMock(side_effect=[order, {**order, "status": "cancelado"}]))
        with (patch.object(order_service, "col_orders", return_value=collection),
              patch.object(order_service.manager, "broadcast", AsyncMock()) as broadcast):
            await service.update_status("W", "cancelado", {"staffId": "staff"})
            await service.update_status("W", "cancelado", {"staffId": "staff"})
            await asyncio.sleep(0)
        broadcast.assert_awaited_once_with({
            "type": "order_updated", "orderId": "W", "status": "cancelado", "fromKitchen": True,
            "deliveryMethod": "delivery",
        })
