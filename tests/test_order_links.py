from datetime import datetime
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from pydantic import ValidationError

from app.routers import order_links as api
from app.services.menu_rates import LIMA
from app.services.order_links import OrderLinkUnavailable, menus_for_order_link, next_custom_opening
from app.services.menu_hours import menu_is_open


class OrderLinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.menu = {
            "id": "menu", "isActive": True, "courses": {"fondo": ["plato"]},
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

    def test_names_phones_and_hour_ranges_are_validated(self):
        with self.assertRaises(ValidationError):
            api.LinkCustomer(name="  ", phone="999000111")
        with self.assertRaises(ValidationError):
            api.LinkCustomer(name="Cliente", phone="999")
        with self.assertRaises(ValidationError):
            api.CustomSchedule(mode="custom", days={1}, start="11:30", end="09:00")
        self.assertEqual(api.LinkSettings(name=" Hiro ").schedule.mode, "pickup")

    async def test_link_checkout_builds_customer_and_pricing_context_server_side(self):
        request_id = uuid4()
        body = api.LinkOrderIn(
            customer={"name": "Cliente", "phone": "+51 999000111"},
            consentAccepted=True, checkout={"requestId": request_id, "expectedTotal": 13, "deliveryMethod": "delivery"},
        )
        with patch.object(api.orders, "create_order", AsyncMock(return_value={"success": True})) as save:
            await api.submit_link_order("hiro", body)
        payload = save.await_args.args[0]
        self.assertEqual(payload["checkout"], {"deliveryMethod": "pickup", "expectedTotal": 13})
        self.assertEqual(payload["customer"], {
            "firstName": "Cliente", "lastName": "", "email": "", "phone": "+51999000111",
        })
        self.assertEqual(save.await_args.kwargs, {"link_id": "hiro", "request_id": request_id})
