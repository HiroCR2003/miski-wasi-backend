import unittest
from datetime import datetime

from pydantic import ValidationError

from app.routers.admin_catalog import PublishMenuIn
from app.services.menu_hours import DEFAULT_SERVICE_HOURS, menu_is_open, menu_opening_at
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
