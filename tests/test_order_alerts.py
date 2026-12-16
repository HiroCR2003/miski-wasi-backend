import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from app.db import table_workflow
from app.routers import orders as order_api
from app.services import order_reminders, order_service
from app.services.email_service import EmailService, settings
from app.services.staff_push import order_notice


class OrderAlertsTests(unittest.IsolatedAsyncioTestCase):
    async def test_pickup_dispatch_from_old_panel_saves_ready_and_sends_one_ready_email(self):
        order = {"status": "created", "payload": {"checkout": {"deliveryMethod": "pickup"},
                 "customer": {"email": "ana@example.com", "firstName": "Ana"}}}
        ready = {**order, "status": "listo_recojo"}
        collection = Mock(find_one=AsyncMock(side_effect=[order, ready]), find_one_and_update=AsyncMock(return_value=order))
        request = order_api.UpdateOrderStatusIn(status="en_camino")
        with (patch.object(order_service, "col_orders", return_value=collection),
              patch.object(order_service.manager, "broadcast", AsyncMock()) as broadcast,
              patch.object(order_api.email_svc, "send_status_update", AsyncMock()) as mail):
            for _ in range(2):
                response = await order_api.update_order_status("R", request, {"staffId": "staff"})
                self.assertEqual(response["newStatus"], "listo_recojo")
            await asyncio.sleep(0)
        collection.find_one_and_update.assert_awaited_once_with(
            {"orderId": "R", "channel": {"$ne": "mesa"}, "status": "created"}, {"$set": {"status": "listo_recojo"}},
        )
        mail.assert_awaited_once_with("R", "ana@example.com", "Ana", "listo_recojo", pickup=True)
        broadcast.assert_awaited_once_with({"type": "order_updated", "orderId": "R", "status": "listo_recojo", "deliveryMethod": "pickup"})

    async def test_historical_pickup_can_be_collected_and_delivery_or_link_can_be_sent(self):
        service = order_service.OrderService()
        pickup = {"status": "en_camino", "payload": {"checkout": {"deliveryMethod": "pickup"}}}
        with patch.object(order_service, "col_orders", return_value=Mock(find_one=AsyncMock(return_value=pickup.copy()))):
            self.assertEqual((await service.get_order("R"))["status"], "listo_recojo")
        linked = {"channel": "enlace", "status": "created", "payload": pickup["payload"]}
        delivery = {"status": "created", "payload": {"checkout": {"deliveryMethod": "delivery"}}}
        for order, status in [(pickup, "entregado"), (linked, "en_camino"), (delivery, "en_camino")]:
            collection = Mock(find_one=AsyncMock(return_value=order), find_one_and_update=AsyncMock(return_value=order))
            with (patch.object(order_service, "col_orders", return_value=collection),
                  patch.object(order_service.manager, "broadcast", AsyncMock())):
                result = await service.update_status("R", status, {"staffId": "staff"})
                await asyncio.sleep(0)
            self.assertEqual(result["status"], status)
            self.assertEqual(result["pickup"], order is pickup)

    async def test_pickup_cannot_skip_ready_or_overwrite_a_concurrent_update(self):
        pickup = {"status": "created", "payload": {"checkout": {"deliveryMethod": "pickup"}}}
        collection = Mock(find_one=AsyncMock(return_value=pickup), find_one_and_update=AsyncMock(return_value=None))
        with patch.object(order_service, "col_orders", return_value=collection):
            with self.assertRaises(HTTPException) as skipped:
                await order_api.update_order_status("R", order_api.UpdateOrderStatusIn(status="entregado"), {"staffId": "staff"})
            self.assertEqual(skipped.exception.status_code, 409)
            collection.find_one_and_update.assert_not_awaited()
            with self.assertRaises(HTTPException) as changed:
                await order_api.update_order_status("R", order_api.UpdateOrderStatusIn(status="listo_recojo"), {"staffId": "staff"})
            self.assertEqual(changed.exception.status_code, 409)

    async def test_pickup_email_copy_matches_each_stage(self):
        service = EmailService()
        with patch.object(service, "send_email_sync") as send:
            await service.send_order_confirmation("R", "ana@example.com", "Ana", 15, pickup=True)
            await service.send_status_update("R", "ana@example.com", "Ana", "listo_recojo", pickup=True)
            await service.send_status_update("R", "ana@example.com", "Ana", "entregado", pickup=True)
            await service.send_status_update("D", "ana@example.com", "Ana", "en_camino")
        messages = [call.args for call in send.call_args_list if call.args[0] == "ana@example.com"]
        self.assertIn("listo para recojo", messages[0][2])
        self.assertNotIn("en camino", messages[0][2])
        self.assertIn("listo para recojo", messages[1][1])
        self.assertIn("Puedes recogerlo", messages[1][2])
        self.assertIn("fue recogido", messages[2][2])
        self.assertIn("En camino", messages[3][2])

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
