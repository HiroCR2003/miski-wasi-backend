import unittest
from datetime import datetime

from app.services.menu_rates import LIMA, table_checkout_at
from app.services.pricing import PriceChanged, price_order
from app.services.table_session_rules import account_total


def lima(hour, minute=0, second=0, day=10):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=LIMA).timestamp()


class MenuRatesTest(unittest.TestCase):
    def setUp(self):
        self.menus = [{
            "id": "menu", "name": "Menú", "price": 18, "isActive": True,
            "timePrices": {
                "mesa": {"before": "13:00", "earlyPrice": 13, "regularPrice": 15},
                "pickup": {"before": "11:30", "earlyPrice": 13, "regularPrice": 15},
            },
            "courses": {"bebida": ["jugo"]},
        }]
        self.items = [
            {"id": "jugo", "name": "Jugo", "category": "bebida", "surcharge": 1},
            {"id": "carta", "name": "Plato", "category": "carta", "price": 20},
        ]
        self.extras = [{"id": "extra", "name": "Huevo", "price": 2, "isGlobal": True}]

    def price(self, method, at, **checkout):
        return price_order({
            "cartMenus": [{"menuId": "menu", "qty": 2, "picks": {"bebida": "jugo"}, "extras": [{"id": "extra"}]}],
            "cart": [{"itemId": "carta", "qty": 1}],
            "checkout": {"deliveryMethod": method, **checkout},
        }, self.menus, self.items, self.extras, at=at)

    def test_pickup_uses_received_time_and_only_changes_the_menu(self):
        early = self.price("pickup", lima(11, 29, 59))
        regular = self.price("pickup", lima(11, 30))
        self.assertEqual(early["cartMenus"][0]["price"], 16)
        self.assertEqual(regular["cartMenus"][0]["price"], 18)
        self.assertEqual(early["totals"]["total"], 52)
        self.assertIs(table_checkout_at(early, lima(14)), early)
        self.assertEqual(regular["totals"]["total"], 56)
        self.assertEqual(self.price("delivery", lima(11, 29))["totals"]["subtotal"], 62)

    def test_pickup_mismatch_requires_confirming_updated_amount(self):
        with self.assertRaises(PriceChanged) as changed:
            self.price("pickup", lima(11, 30), expectedTotal=52)
        self.assertEqual(changed.exception.total, 56)
        self.assertEqual(self.price("pickup", lima(11, 30), expectedTotal=56)["totals"]["total"], 56)

    def test_open_table_reprices_at_checkout_using_saved_rate(self):
        ordered = self.price("mesa", lima(12, 40))
        self.menus[0]["timePrices"]["mesa"]["regularPrice"] = 99
        self.assertEqual(ordered["totals"]["total"], 52)
        self.assertEqual(table_checkout_at(ordered, lima(12, 59, 59))["totals"]["total"], 52)
        results = table_checkout_at(ordered, lima(13))
        self.assertEqual(results["cartMenus"][0]["price"], 18)
        self.assertEqual(results["cart"][0]["lineTotal"], 20)
        self.assertEqual(results["totals"]["total"], 56)
        self.assertEqual(results["checkout"]["granTotal"], 56)
        self.assertEqual(table_checkout_at(results, lima(9, day=11))["totals"]["total"], 56)
        self.assertEqual(account_total([
            {"status": "servido", "payload": ordered}, {"status": "rechazado", "payload": ordered},
        ], lima(13)), 56)
