import unittest

from app.services.ticket_rules import grouped_starters, ticket_types


def menu(qty, entry_id="", name=""):
    return {"qty": qty, "picks": {"entrada": entry_id}, "pickNames": {"entrada": name}}


class TicketRulesTest(unittest.TestCase):
    def test_confirmed_table_prints_kitchen_before_starters(self):
        order = {"channel": "mesa", "status": "confirmado", "payload": {"cartMenus": [menu(1, "mote")]}}
        self.assertEqual(ticket_types(order, automatic=True), ["kitchen", "starters"])
        self.assertEqual(ticket_types(order, include_starters=False), ["kitchen"])

    def test_starters_are_grouped_by_choice(self):
        order = {"payload": {"cartMenus": [menu(2, "mote"), menu(3, "mote", "Caldo de mote"),
                                         menu(1, "papa", "Papa rellena"), menu(4)]}}
        self.assertEqual(grouped_starters(order), [
            {"name": "Caldo de mote", "qty": 5}, {"name": "Papa rellena", "qty": 1},
        ])

    def test_starter_printing_keeps_different_indications_separate(self):
        starter = menu(1, "salad", "Ensalada")
        result = grouped_starters({"payload": {"cartMenus": [starter, {**starter, "note": "Aliño aparte"}]}})
        self.assertEqual(result, [
            {"name": "Ensalada", "qty": 1}, {"name": "Ensalada", "qty": 1, "note": "Aliño aparte"},
        ])

    def test_no_starters_for_carta_or_skipped_choices(self):
        for menus in ([], [menu(2), menu(1, "sin_entrada", "Sin entrada")]):
            order = {"channel": "mesa", "status": "confirmado",
                     "payload": {"cartMenus": menus, "cart": [{"name": "Tallarín", "qty": 1}]}}
            self.assertEqual(ticket_types(order), ["kitchen"])

    def test_pending_rejected_and_voided_never_print(self):
        for status in ("por_confirmar", "rechazado", "anulado"):
            with self.subTest(status=status):
                self.assertEqual(ticket_types({"channel": "mesa", "status": status}), [])

    def test_finished_table_can_only_print_manually(self):
        for status in ("servido", "finalizado"):
            with self.subTest(status=status):
                order = {"channel": "mesa", "status": status}
                self.assertEqual(ticket_types(order, automatic=True), [])
                self.assertEqual(ticket_types(order), ["kitchen"])

    def test_delivery_prints_kitchen_only_on_arrival(self):
        order = {"status": "created", "payload": {"cartMenus": [menu(1, "mote")]}}
        self.assertEqual(ticket_types(order, automatic=True), ["kitchen"])
        self.assertEqual(ticket_types({**order, "status": "en_camino"}, automatic=True), [])
