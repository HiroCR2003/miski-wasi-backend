import unittest

from app.services.table_order_rules import (
    DuplicateTableOrder,
    TableOrderGuard,
    TableOrderLimit,
    order_fingerprint,
    validate_cart_limits,
)


class TableOrderRulesTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.guard = TableOrderGuard(lambda: self.now)

    def test_counts_lines_and_units_across_both_carts(self):
        validate_cart_limits([{"qty": 2}] * 6, [{"qty": 2}] * 4)
        with self.assertRaisesRegex(TableOrderLimit, "10 líneas"):
            validate_cart_limits([{"qty": 1}] * 10, [{"qty": 1}])
        with self.assertRaisesRegex(TableOrderLimit, "20 unidades"):
            validate_cart_limits([{"qty": 19}], [{"qty": 2}])

    def test_device_limit_applies_across_addresses_and_expires(self):
        for attempt in range(5):
            with self.guard.reserve("device", attempt, "table", "fingerprint", True):
                pass
        self.now = 599
        with self.assertRaisesRegex(TableOrderLimit, "dispositivo"):
            with self.guard.reserve("device", "ip", "other table", "new", True):
                pass
        self.now = 600
        with self.guard.reserve("device", "ip", "table", "fingerprint", False):
            pass

    def test_ip_limit_applies_across_devices(self):
        for device in range(60):
            with self.guard.reserve(device, "ip", "table", "fingerprint", False):
                pass
        with self.assertRaisesRegex(TableOrderLimit, "60 pedidos en 10 minutos"):
            with self.guard.reserve("new", "ip", "table", "new", False):
                pass
        with self.guard.reserve("new", "other ip", "table", "new", False):
            pass
        self.now = 600
        with self.guard.reserve("new", "ip", "table", "new", False):
            pass

    def test_concurrent_duplicate_can_only_enter_with_confirmation(self):
        with self.guard.reserve("device", "ip", "table", "fingerprint", False):
            with self.assertRaises(DuplicateTableOrder):
                with self.guard.reserve("device", "ip", "table", "fingerprint", False):
                    pass
            with self.guard.reserve("device", "ip", "other table", "fingerprint", False):
                pass
            with self.guard.reserve("device", "ip", "table", "fingerprint", True):
                pass

    def test_failed_insert_releases_reservation(self):
        for _ in range(6):
            with self.assertRaisesRegex(RuntimeError, "Mongo"):
                with self.guard.reserve("device", "ip", "table", "fingerprint", False):
                    raise RuntimeError("Mongo no disponible")
        with self.guard.reserve("device", "ip", "table", "fingerprint", False):
            pass

    def test_fingerprint_ignores_price_order_and_line_splits(self):
        dish = {"itemId": "plato", "qty": 1, "bebida": "", "extras": [{"id": "extra2"}, {"id": "extra1"}]}
        menu = {"menuId": "ejecutivo", "qty": 1, "picks": {"fondo": "segundo"}, "extras": []}
        original = {"cart": [dish, {**dish, "itemId": "otro"}, dish], "cartMenus": [menu], "note": "Sin hielo"}
        equivalent = {
            **original,
            "cart": [{**dish, "itemId": "otro"}, {**dish, "qty": 2, "price": 999, "extras": dish["extras"][::-1]}],
        }
        self.assertEqual(order_fingerprint(original), order_fingerprint(equivalent))
        self.assertNotEqual(order_fingerprint(original), order_fingerprint({**original, "note": "Con hielo"}))
        self.assertNotEqual(order_fingerprint(original), order_fingerprint({**original, "cartMenus": [
            {**menu, "picks": {"fondo": "otro segundo"}},
        ]}))
