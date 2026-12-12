import unittest
from unittest.mock import AsyncMock, patch

from app.services.table_session_rules import InvalidTableOrderTransition
from app.services.table_sessions import TableSessions, table_overview


class TableReleaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = TableSessions()
        self.session = {"id": "visit", "tableId": "table", "status": "open", "openedAt": 100, "devices": []}
        self.actor = {"staffId": "waiter", "name": "Mozo"}
        self.payload = {
            "cartMenus": [{
                "qty": 1, "price": 13, "tableRate": {"cutoffAt": 150, "earlyPrice": 13, "regularPrice": 15, "addons": 0},
            }],
            "cart": [],
            "totals": {"menusSubtotal": 13, "subtotal": 13, "total": 13},
        }
        self.order = {
            "orderId": "first", "status": "confirmado", "tableId": "table", "tableCode": "1", "createdAt": 120,
            "sessionId": "visit", "payload": self.payload,
        }
        self.service.current = AsyncMock(return_value=self.session)
        self.service.visible_orders = AsyncMock(return_value=[self.order])

        async def run(table_id, plan):
            self.assertEqual(table_id, "table")
            self.result, self.operation = await plan()
            return self.result

        self.service.workflow.run = run

    async def test_release_finishes_all_comandas_and_freezes_the_price(self):
        self.service.visible_orders.return_value = [
            self.order, {**self.order, "orderId": "second", "status": "servido"},
            {**self.order, "orderId": "voided", "status": "anulado"},
        ]
        with patch("app.services.table_sessions.time.time", return_value=200):
            result = await self.service.release("table", self.actor, session_id="visit", order_ids=["second", "first"])
        self.assertEqual(result, {"status": "abierta", "orderIds": ["first", "second"]})
        self.assertEqual(self.operation["session"]["status"], "closed")
        self.assertEqual(self.operation["events"][0]["action"], "release")
        self.assertNotIn("paidTotal", self.operation["session"])
        for change, message in zip(self.operation["orderChanges"], self.operation["messages"], strict=True):
            self.assertEqual(change["fields"]["finalizedAt"], 200)
            self.assertEqual(change["fields"]["payload"]["totals"]["total"], 15)
            self.assertEqual(message["status"], "finalizado")
        receipt = await self.service.receipt({**self.order, **self.operation["orderChanges"][0]["fields"]})
        self.assertEqual(receipt["total"], 15)
        self.assertTrue(receipt["sessionClosed"])

    async def test_release_rejects_pending_orders_and_outdated_confirmations(self):
        with self.assertRaisesRegex(InvalidTableOrderTransition, "ocupación"):
            await self.service.release("table", self.actor, session_id="old-visit", order_ids=["first"])
        with self.assertRaisesRegex(InvalidTableOrderTransition, "pedidos de la mesa cambiaron"):
            await self.service.release("table", self.actor, session_id="visit", order_ids=[])
        self.service.visible_orders.return_value.append({**self.order, "status": "por_confirmar", "orderId": "pending"})
        with self.assertRaisesRegex(InvalidTableOrderTransition, "por confirmar"):
            await self.service.release("table", self.actor, session_id="visit", order_ids=["first"])
        self.assertEqual(self.session["status"], "open")

    def test_plan_calls_unused_tables_open_and_tables_with_orders_occupied(self):
        table = {"id": "table"}
        self.assertEqual(table_overview(table, None, [], 180)["status"], "abierta")
        self.assertEqual(table_overview(table, self.session, [], 180)["status"], "abierta")
        confirmed = table_overview(table, self.session, [self.order], 180)
        self.assertEqual(confirmed["status"], "ocupada")
        self.assertEqual(confirmed["orderCount"], 1)
        self.assertEqual(confirmed["total"], 15)
        pending = table_overview(table, None, [{**self.order, "status": "por_confirmar"}], 180)
        self.assertEqual(pending["status"], "ocupada")
        self.assertEqual(pending["pendingCount"], 1)
