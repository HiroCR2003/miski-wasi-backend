import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from fastapi import HTTPException, Response
from pydantic import ValidationError

from app.main import app
from app.routers import catalog, staff_tables
from app.schemas.order import StaffTableOrderIn
from app.routers.admin_catalog import PublishMenuIn
from app.services import catalog_service, order_service, table_orders
from app.services.delivery_availability import DeliveryPaused
from app.services.menu_hours import DEFAULT_SERVICE_HOURS, menu_closing_at, menu_is_open, menu_opening_at
from app.services.menu_rates import LIMA, table_checkout_at
from app.services.pricing import PricingError, price_order


class MenuHoursTest(unittest.TestCase):
    def setUp(self):
        self.menu = {
            "id": "today", "name": "Menú del día", "isActive": True, "price": 18,
            "serviceHours": DEFAULT_SERVICE_HOURS,
            "timePrices": {
                "pickup": {"before": "11:30", "earlyPrice": 13, "regularPrice": 15},
                "mesa": {"before": "13:00", "earlyPrice": 13, "regularPrice": 15},
            },
        }

    @staticmethod
    def at(clock):
        return datetime.fromisoformat(f"2026-12-10T{clock}").replace(tzinfo=LIMA).timestamp()

    def quote(self, method, clock):
        return price_order({"cartMenus": [{"menuId": "today", "qty": 1}], "checkout": {"deliveryMethod": method}},
                           [self.menu], [], [], at=self.at(clock))

    def test_opening_includes_the_first_minute_and_closing_excludes_the_last(self):
        for method, before, opens, last, closes in (
            ("delivery", "08:59", "09:00", "11:59", "12:00"),
            ("pickup", "08:59", "09:00", "13:59", "14:00"),
            ("mesa", "11:59", "12:00", "15:59", "16:00"),
        ):
            with self.subTest(method=method):
                self.assertFalse(menu_is_open(self.menu, method, before))
                self.assertTrue(menu_is_open(self.menu, method, opens))
                self.assertTrue(menu_is_open(self.menu, method, last))
                self.assertFalse(menu_is_open(self.menu, method, closes))

    def test_closing_limits_new_menu_orders_and_existing_checkouts_keep_their_rate(self):
        self.assertEqual(self.quote("pickup", "11:29")["totals"]["total"], 13)
        self.assertEqual(self.quote("pickup", "11:30")["totals"]["total"], 15)
        with self.assertRaisesRegex(PricingError, "horario"):
            self.quote("delivery", "12:00")
        table = self.quote("mesa", "12:00")
        self.assertEqual(table["totals"]["total"], 13)
        with self.assertRaisesRegex(PricingError, "horario"):
            self.quote("mesa", "16:00")
        self.assertEqual(table_checkout_at(table, self.at("16:05"))["totals"]["total"], 15)

    def test_legacy_opening_and_input_validation(self):
        self.assertTrue(menu_is_open({}, "mesa", "07:00"))
        self.assertFalse(menu_is_open({"visibleFrom": "11:00"}, "pickup", "10:59"))
        self.assertTrue(menu_is_open({"visibleFrom": "11:00"}, "pickup", "11:00"))
        hours = {**DEFAULT_SERVICE_HOURS, "mesa": {"from": "16:00", "until": "12:00"}}
        with self.assertRaises(ValidationError):
            PublishMenuIn(price=15, serviceHours=hours)

    def test_opening_timestamp_uses_lima_date_and_method(self):
        scheduled = {**self.menu, "date": "2026-12-10", "visibleFrom": "08:00"}
        self.assertEqual(menu_opening_at(scheduled, "mesa"), self.at("12:00"))
        self.assertEqual(menu_opening_at(scheduled, "pickup"), self.at("09:00"))
        self.assertEqual(menu_opening_at({"date": scheduled["date"]}, "mesa"), self.at("00:00"))
        self.assertEqual(menu_opening_at({"date": scheduled["date"], "visibleFrom": "08:00"}, "mesa"), self.at("08:00"))
        self.assertIsNone(menu_opening_at({**scheduled, "date": "2026-02-30"}, "mesa"))

    def test_closing_timestamp_uses_table_hours_or_the_end_of_the_legacy_day(self):
        scheduled = {**self.menu, "date": "2026-12-10"}
        self.assertEqual(menu_closing_at(scheduled, "mesa"), self.at("16:00"))
        self.assertEqual(menu_closing_at({"date": scheduled["date"]}, "mesa"), self.at("00:00") + 86400)
        self.assertIsNone(menu_closing_at({**scheduled, "date": "2026-02-30"}, "mesa"))


class QrServiceHoursTest(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def cursor(documents):
        cursor = MagicMock()
        cursor.sort.return_value = cursor
        cursor.to_list = AsyncMock(return_value=documents)
        cursor.__aiter__.return_value = documents
        return cursor

    def setUp(self):
        self.schedule = {
            "id": "today", "date": "2026-12-10", "name": "Menú del día", "isActive": True,
            "serviceHours": DEFAULT_SERVICE_HOURS, "price": 15, "courses": {"fondo": ["pollo"]}, "carta": ["combo"],
        }
        menus = MagicMock(find=MagicMock(side_effect=self.find_menus))
        main = {"id": "pollo", "name": "Pollo al horno", "menuType": "menu_diario", "price": 12}
        carta = {"id": "combo", "name": "Combo Parrillero", "menuType": "carta", "price": 20}
        self.enterContext(patch.object(catalog_service, "col_menus", return_value=menus))
        self.enterContext(patch.object(table_orders, "col_menus", return_value=menus))
        self.enterContext(patch.object(catalog_service, "col_items", return_value=MagicMock(
            find=MagicMock(return_value=self.cursor([main, carta])))))
        self.enterContext(patch.object(catalog_service, "col_extras", return_value=MagicMock(
            find=MagicMock(return_value=self.cursor([])))))
        self.enterContext(patch.object(catalog_service, "daily_dish_stock", new_callable=AsyncMock, return_value={}))
        self.clock = self.enterContext(patch.object(table_orders, "time"))

    def find_menus(self, query, projection):
        date_filter = query["date"]
        day = self.schedule["date"]
        date_matches = day >= date_filter["$gte"] if isinstance(date_filter, dict) else day == date_filter
        matches = self.schedule["isActive"] == query["isActive"] and date_matches
        return self.cursor([self.schedule.copy()] if matches else [])

    async def test_qr_carta_follows_the_active_table_schedule(self):
        for clock, available, next_opening, next_closing in (
            ("11:59", False, "12:00", None),
            ("12:00", True, None, "16:00"),
            ("15:59", True, None, "16:00"),
            ("16:00", False, None, None),
        ):
            with self.subTest(clock=clock):
                self.clock.return_value = MenuHoursTest.at(clock)
                catalog = await table_orders.qr_catalog()
                self.assertEqual(bool(catalog["cart"]), available)
                self.assertEqual(bool(catalog["menus"]), available)
                self.assertEqual(catalog["nextMenuAt"], MenuHoursTest.at(next_opening) if next_opening else None)
                self.assertEqual(catalog["nextMenuCloseAt"], MenuHoursTest.at(next_closing) if next_closing else None)

    async def test_qr_carta_stays_closed_until_there_is_a_published_menu_with_table_hours(self):
        body = SimpleNamespace(cartMenus=[], cart=[{"itemId": "combo", "qty": 1}], note=None)
        self.clock.return_value = MenuHoursTest.at("12:00")
        original = self.schedule.copy()
        for changes in (
            {"isActive": False},
            {"serviceHours": None, "visibleFrom": "11:00"},
            {"courses": {}},
        ):
            with self.subTest(changes=changes):
                self.schedule = {**original, **changes}
                catalog = await table_orders.qr_catalog()
                self.assertEqual(catalog["cart"], [])
                self.assertEqual(catalog["menus"], [])
                self.assertIsNone(catalog["nextMenuAt"])
                with self.assertRaisesRegex(PricingError, "no hay pedidos disponibles"):
                    await table_orders.TableOrderService.priced_cart(body)

    async def test_qr_submission_rejects_carta_outside_hours(self):
        service = table_orders.TableOrderService()
        table = {"id": "table"}
        body = SimpleNamespace(deviceId="test", cartMenus=[], cart=[{"itemId": "combo", "qty": 1}], note=None)
        with patch.object(table_orders.table_session_service, "check_blocked", new_callable=AsyncMock):
            for clock in ("11:59", "16:00"):
                with self.subTest(clock=clock):
                    self.clock.return_value = MenuHoursTest.at(clock)
                    with self.assertRaisesRegex(PricingError, "no hay pedidos disponibles"):
                        await service.submit(body, table, table, "test")
        self.clock.return_value = MenuHoursTest.at("12:00")
        order = await service.priced_cart(body)
        self.assertEqual(order["totals"]["total"], 20)

    async def test_staff_can_finish_the_visit_after_accepting_new_orders_has_closed(self):
        self.clock.return_value = MenuHoursTest.at("16:05")
        table = {"id": "table", "code": "1", "zone": "salon"}
        actor = {"staffId": "staff", "name": "Mozo", "role": "mozo"}
        release_result = {"status": "abierta", "orderIds": ["comanda"]}

        with (patch.object(staff_tables.tables, "active_table", AsyncMock(return_value=table)),
              patch.object(staff_tables.tables, "detail", AsyncMock(return_value={
                  **table, "status": "ocupada", "orders": [{"orderId": "comanda", "status": "confirmado"}],
              })),
              patch.object(staff_tables.tables, "release", AsyncMock(return_value=release_result)) as release):
            response = Response()
            menu = await staff_tables.staff_table_menu("table", response)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(menu["menus"], [])
            self.assertEqual(menu["cart"], [])
            order = StaffTableOrderIn(cart=[{"itemId": "combo", "qty": 1}])
            with self.assertRaises(HTTPException) as blocked:
                await staff_tables.take_order("table", order, actor)
            self.assertEqual(blocked.exception.status_code, 422)
            self.assertIn("no hay pedidos disponibles", blocked.exception.detail)
            detail = await staff_tables.table_detail("table")
            self.assertEqual(detail["orders"][0]["status"], "confirmado")
            self.assertIn("post", app.openapi()["paths"]["/api/staff/tables/{table_id}/liberar"])
            result = await staff_tables.release_table(
                "table", staff_tables.ReleaseTableIn(sessionId="visita", orderIds=["comanda"]), actor,
            )
            self.assertEqual(result, release_result)
            release.assert_awaited_once_with(
                "table", {"staffId": "staff", "name": "Mozo"}, session_id="visita", order_ids=["comanda"],
            )


class WebCartaServiceHoursTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.menu = {
            "id": "today", "isActive": True, "courses": {"fondo": ["pollo"]},
            "serviceHours": {"delivery": {"from": "12:00", "until": "13:00"},
                             "pickup": {"from": "12:00", "until": "14:00"}},
        }

    async def test_client_carta_opens_only_for_published_and_enabled_web_modalities(self):
        for clock, publish, delivery, expected in (
            ("12:00", False, True, []),
            ("11:59", True, True, []),
            ("12:00", True, True, ["delivery", "pickup"]),
            ("12:00", True, False, ["pickup"]),
            ("13:00", True, True, ["pickup"]),
            ("14:00", True, True, []),
        ):
            with self.subTest(clock=clock, published=publish, delivery=delivery):
                now = datetime.fromtimestamp(MenuHoursTest.at(clock), LIMA)
                with (patch.object(catalog, "datetime", Mock(now=Mock(return_value=now))),
                      patch.object(catalog, "delivery_enabled", AsyncMock(return_value=delivery)),
                      patch.object(catalog, "get_free_delivery_minimum", AsyncMock(return_value=42.50)),
                      patch.object(catalog, "daily_dish_stock", AsyncMock(return_value={})),
                      patch.object(catalog.svc, "get_web_transitions", AsyncMock(return_value={})),
                      patch.object(catalog.svc, "get_menus", AsyncMock(return_value=[{**self.menu, "isActive": publish}]))):
                    result = await catalog.get_delivery_availability(Response())
                self.assertEqual(result["availableMethods"], expected)
                self.assertEqual(result["freeDeliveryMinimum"], 42.50)

    async def test_carta_availability_reports_only_configured_extras_for_each_open_method(self):
        menus = [
            {**self.menu, "extras": ["both", "table"]},
            {**self.menu, "id": "later", "extras": ["takeout"], "serviceHours": {
                "pickup": {"from": "12:00", "until": "14:00"},
            }},
        ]
        extras = [{"id": "both"}, {"id": "table", "channel": "mesa"},
                  {"id": "takeout", "channel": "takeout"}, {"id": "other", "isGlobal": True}]
        now = datetime.fromtimestamp(MenuHoursTest.at("12:00"), LIMA)
        with (patch.object(catalog, "datetime", Mock(now=Mock(return_value=now))),
              patch.object(catalog, "delivery_enabled", AsyncMock(return_value=True)),
              patch.object(catalog, "get_free_delivery_minimum", AsyncMock(return_value=None)),
              patch.object(catalog, "daily_dish_stock", AsyncMock(return_value={})),
              patch.object(catalog.svc, "get_web_transitions", AsyncMock(return_value={})),
              patch.object(catalog.svc, "get_menus", AsyncMock(return_value=menus)),
              patch.object(catalog.svc, "get_extras", AsyncMock(return_value=extras))):
            result = await catalog.get_delivery_availability(Response())
        self.assertEqual(result["extraIdsByMethod"], {"delivery": ["both"], "pickup": ["both", "takeout"]})

    async def test_order_with_carta_cannot_bypass_the_selected_modality_hours(self):
        with (patch.object(order_service, "time", Mock(time=Mock(return_value=MenuHoursTest.at("13:00")))),
              patch.object(order_service.catalog_svc, "get_menus", AsyncMock(return_value=[self.menu])),
              patch.object(order_service.catalog_svc, "get_items", AsyncMock(return_value=[])),
              patch.object(order_service.catalog_svc, "get_extras", AsyncMock(return_value=[])),
              patch.object(order_service, "delivery_enabled", AsyncMock(return_value=True)) as delivery,
              patch.object(order_service, "price_order", side_effect=PricingError("precio validado")) as price):
            line = {"cart": [{"itemId": "combo", "qty": 1}], "consentAccepted": True}
            service = order_service.OrderService()
            with self.assertRaisesRegex(PricingError, "La Carta no está disponible"):
                await service.create_order({**line, "checkout": {"deliveryMethod": "delivery"}})
            price.assert_not_called()
            with self.assertRaisesRegex(PricingError, "precio validado"):
                await service.create_order({**line, "checkout": {"deliveryMethod": "pickup"}})
            price.assert_called_once()
            delivery.return_value = False
            with self.assertRaises(DeliveryPaused):
                await service.create_order({**line, "checkout": {"deliveryMethod": "delivery"}})
