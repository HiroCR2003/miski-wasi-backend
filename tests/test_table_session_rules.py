import unittest

from app.services.table_session_rules import (
    BLOCKED_MESSAGE, ORDER_ACTIONS, InvalidTableOrderTransition, account_total, decide_order, next_order_status,
)


class TableSessionRulesTest(unittest.TestCase):
    def test_blocked_device_cannot_order_even_after_table_change(self):
        session = {"devices": [{"deviceId": "phone", "status": "blocked", "approvedBy": "mozo"}]}
        for changed in (True, False):
            with self.assertRaisesRegex(PermissionError, BLOCKED_MESSAGE):
                decide_order(session, "phone", changed)

    def test_approved_device_confirms_directly(self):
        session = {"devices": [{"deviceId": "phone", "status": "approved", "approvedBy": "mozo"}]}
        self.assertEqual(decide_order(session, "phone", False), ("confirmado", False))

    def test_first_device_is_approved_automatically(self):
        self.assertEqual(decide_order({"devices": []}, "phone", False), ("confirmado", True))

    def test_first_order_from_the_scanned_table_confirms_and_approves_phone(self):
        self.assertEqual(decide_order(None, "phone", False), ("confirmado", True))

    def test_new_phone_is_pending_after_a_staff_order(self):
        self.assertEqual(
            decide_order({"devices": []}, "phone", False, has_orders=True), ("por_confirmar", False)
        )

    def test_new_phone_at_an_occupied_table_or_changed_table_goes_to_pending(self):
        populated = {"devices": [{"deviceId": "phone", "status": "approved", "approvedBy": "mozo"}]}
        for session, device, changed in (
            (None, "phone", True), (populated, "other", False),
            (populated, "phone", True), ({"devices": []}, "phone", True),
            ({"devices": [{"deviceId": "old", "status": "blocked", "approvedBy": "mozo"}]}, "phone", False),
        ):
            with self.subTest(session=session, device=device, changed=changed):
                self.assertEqual(decide_order(session, device, changed), ("por_confirmar", False))

    def test_valid_and_invalid_transitions(self):
        for action, (before, after) in ORDER_ACTIONS.items():
            with self.subTest(action=action):
                self.assertEqual(next_order_status(before, action, "Motivo"), after)
                for invalid in {"por_confirmar", "confirmado", "servido", "rechazado", "anulado"} - {before}:
                    with self.assertRaises(InvalidTableOrderTransition):
                        next_order_status(invalid, action, "Motivo")
        with self.assertRaises(InvalidTableOrderTransition):
            next_order_status("confirmado", "void", " ")

    def test_bill_uses_only_confirmed_and_served_orders(self):
        orders = [
            {"status": status, "payload": {"totals": {"total": total}}}
            for status, total in (
                ("confirmado", 14.10), ("servido", 6.20), ("anulado", 100),
                ("rechazado", 100), ("por_confirmar", 100),
            )
        ]
        self.assertEqual(account_total(orders), 20.30)
        self.assertEqual(account_total([]), 0)
