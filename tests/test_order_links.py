from datetime import datetime
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from pydantic import ValidationError

from app.routers import order_links as api
from app.schemas.order import CustomerInfo
from app.services.menu_rates import LIMA
from app.services.order_links import OrderLinkUnavailable, menus_for_order_link, next_custom_opening, order_link_catalog
from app.services.menu_hours import menu_is_open
from app.services.pricing import price_order


class OrderLinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.menu = {
            "id": "menu", "date": "2026-12-15", "isActive": True, "courses": {"fondo": ["plato"]},
            "serviceHours": {"delivery": {"from": "08:00", "until": "11:00"},
                             "pickup": {"from": "12:00", "until": "14:00"}},
        }
        self.catalog = AsyncMock()
        self.catalog.get_published_menus.return_value = [self.menu]
        self.now = datetime(2026, 12, 15, 10, 0, tzinfo=LIMA)
        self.link = {"schedule": {"mode": "custom", "days": [1], "start": "09:00", "end": "11:30"}}

    async def test_custom_hours_override_pickup_window_without_editing_menu(self):
        menus = await menus_for_order_link(self.catalog, self.link, self.now)
        self.assertTrue(menu_is_open(menus[0], "pickup", "10:00"))
        self.assertFalse(menu_is_open(self.menu, "pickup", "10:00"))

    async def test_closed_window_allows_preview_but_rejects_checkout(self):
        closed = self.now.replace(hour=11, minute=30)
        with self.assertRaises(OrderLinkUnavailable):
            await menus_for_order_link(self.catalog, self.link, closed)
        self.assertEqual([menu["id"] for menu in await menus_for_order_link(
            self.catalog, self.link, closed, preview=True,
        )], ["menu"])
        self.assertEqual(
            datetime.fromtimestamp(next_custom_opening(self.link, closed), LIMA),
            datetime(2026, 12, 22, 9, tzinfo=LIMA),
        )

    async def test_inherited_schedule_tracks_menu_changes(self):
        link = {"schedule": {"mode": "pickup"}}
        self.assertFalse(menu_is_open((await menus_for_order_link(self.catalog, link, self.now))[0], "pickup", "10:00"))
        self.menu["serviceHours"]["pickup"]["from"] = "09:00"
        self.assertTrue(menu_is_open((await menus_for_order_link(self.catalog, link, self.now))[0], "pickup", "10:00"))

    async def test_link_exposes_daily_carta_and_included_drink_in_preview_and_during_service(self):
        self.menu.update(carta=["combo"], defaultDrinkId="cedron")
        self.menu["courses"]["bebida"] = ["cedron", "gaseosa"]
        link = {**self.link, "id": "hiro", "name": "Hiro", "deliveryPoint": "", "active": True}
        expected = {"dishIds": ["combo"], "drinkIds": ["cedron", "gaseosa"], "includedDrinkIds": {"combo": "cedron"}}
        with patch("app.services.order_links.daily_dish_stock", AsyncMock(return_value={})):
            active = await order_link_catalog(self.catalog, link, self.now, [], [])
            closed = await order_link_catalog(self.catalog, link, self.now.replace(hour=12), [], [])
        self.assertEqual(active["link"]["cartaSelection"], expected)
        self.assertEqual(closed["link"]["cartaSelection"]["dishIds"], [])
        self.assertEqual(closed["link"]["previewCarta"], expected)

    async def test_link_closes_at_noon_when_the_price_cutoff_is_also_at_noon(self):
        link = {
            "id": "hiro", "name": "Hiro", "deliveryPoint": "", "active": True,
            "schedule": {**self.link["schedule"], "days": [1, 2], "end": "12:00"},
            "rate": {"mode": "custom", "before": "12:00", "earlyPrice": 13, "regularPrice": 15},
        }
        before = self.now.replace(hour=11, minute=59, second=59)
        noon = self.now.replace(hour=12)
        with patch("app.services.order_links.daily_dish_stock", AsyncMock(return_value={})):
            opened = (await order_link_catalog(self.catalog, link, before, [], []))["link"]
            closed = (await order_link_catalog(self.catalog, link, noon, [], []))["link"]
        self.assertEqual(opened["openMenuIds"], ["menu"])
        self.assertTrue(opened["openCarta"])
        self.assertEqual(opened["closesAt"], noon.timestamp())
        self.assertEqual(closed["openMenuIds"], [])
        self.assertFalse(closed["openCarta"])
        self.assertIsNone(closed["closesAt"])
        self.assertEqual(closed["nextOpeningAt"], datetime(2026, 12, 16, 9, tzinfo=LIMA).timestamp())
        with self.assertRaises(OrderLinkUnavailable):
            await menus_for_order_link(self.catalog, link, noon)

    async def test_link_rates_are_independent_of_the_order_window(self):
        pickup_rate = {"before": "11:30", "earlyPrice": 13, "regularPrice": 15}
        self.menu.update(name="Menu", price=15, timePrices={"pickup": pickup_rate},
                         serviceHours={"pickup": {"from": "09:00", "until": "14:00"}})
        custom_rate = {"before": "11:30", "earlyPrice": 12.5, "regularPrice": 16}
        custom_link = {**self.link, "schedule": {**self.link["schedule"], "end": "12:00"},
                       "rate": {"mode": "custom", **custom_rate}}
        inherited_link = {"schedule": {"mode": "pickup"}}
        payload = {"cartMenus": [{"menuId": "menu", "qty": 1, "picks": {"fondo": "plato"}}],
                   "checkout": {"deliveryMethod": "pickup"}}
        items = [{"id": "plato", "name": "Plato", "category": "fondo", "menuType": "menu_diario"}]

        for link, rate in ((inherited_link, pickup_rate), (custom_link, custom_rate)):
            for minute, price in ((29, rate["earlyPrice"]), (30, rate["regularPrice"])):
                with self.subTest(link=link, minute=minute):
                    at = self.now.replace(hour=11, minute=minute)
                    menus = await menus_for_order_link(self.catalog, link, at)
                    preview = await menus_for_order_link(self.catalog, link, at, preview=True)
                    self.assertEqual(preview[0]["timePrices"]["pickup"], rate)
                    self.assertEqual(price_order(payload, menus, items, [], at=at.timestamp())["totals"]["total"], price)
        self.assertEqual(self.menu["timePrices"]["pickup"], pickup_rate)

    def test_link_rate_reuses_catalog_validation(self):
        self.assertEqual(api.LinkSettings(name="Hiro").rate.mode, "pickup")
        for before, early, regular in (("25:00", 13, 15), ("11:30", 16, 15), ("11:30", 12.555, 15)):
            with self.subTest(before=before, early=early, regular=regular), self.assertRaises(ValidationError):
                api.LinkSettings(name="Hiro", rate={
                    "mode": "custom", "before": before, "earlyPrice": early, "regularPrice": regular,
                })

    def test_names_phones_and_hour_ranges_are_validated(self):
        with self.assertRaises(ValidationError):
            api.LinkCustomer(name="  ", phone="999000111")
        with self.assertRaises(ValidationError):
            api.LinkCustomer(name="Cliente", phone="999")
        with self.assertRaises(ValidationError):
            api.LinkCustomer(name="Cliente 1", phone="999000111")
        with self.assertRaises(ValidationError):
            api.CustomSchedule(mode="custom", days={1}, start="11:30", end="09:00")
        self.assertEqual(api.LinkSettings(name=" Hiro ").schedule.mode, "pickup")

    def test_web_order_validates_and_normalizes_customer_contact(self):
        contact = {"firstName": " Ana  María ", "lastName": "D’Ávila-Pérez", "phone": "+51 987-654-321"}
        customer = CustomerInfo(**contact)
        self.assertEqual(customer.model_dump(), {"firstName": "Ana María", "lastName": "D’Ávila-Pérez",
                                                "phone": "987654321", "email": None})
        self.assertEqual(CustomerInfo(**contact, email="  ana@example.com ").email, "ana@example.com")
        for field, value in [("firstName", "Ana2"), ("lastName", "A" * 61), ("email", "ana@"),
                             ("email", "a" * 245 + "@example.com"), ("phone", "887654321"), ("phone", "9a87654321")]:
            with self.subTest(field=field, value=value), self.assertRaises(ValidationError):
                CustomerInfo(**{**contact, field: value})
        self.assertEqual(api.LinkCustomer(name="A" * 80, phone="987654321").name, "A" * 80)
        with self.assertRaises(ValidationError):
            api.LinkCustomer(name="A" * 81, phone="987654321")

    async def test_link_checkout_builds_customer_and_pricing_context_server_side(self):
        request_id = uuid4()
        body = api.LinkOrderIn(
            customer={"name": "Cliente", "phone": "+51 999-000-111"},
            consentAccepted=True, checkout={"requestId": request_id, "expectedTotal": 13, "deliveryMethod": "delivery"},
        )
        with patch.object(api.orders, "create_order", AsyncMock(return_value={"success": True})) as save:
            await api.submit_link_order("hiro", body)
        payload = save.await_args.args[0]
        self.assertEqual(payload["checkout"], {"deliveryMethod": "pickup", "expectedTotal": 13})
        self.assertEqual(payload["customer"], {
            "firstName": "Cliente", "lastName": "", "email": "", "phone": "999000111",
        })
        self.assertEqual(save.await_args.kwargs, {"link_id": "hiro", "request_id": request_id})
