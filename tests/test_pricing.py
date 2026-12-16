import copy
import unittest
from datetime import datetime

from app.services.menu_rates import LIMA
from app.services.pricing import PriceChanged, PricingError, price_order
from app.services.table_orders import public_menu


class PricingTests(unittest.TestCase):
    def setUp(self):
        self.menus = [
            {"id": "current", "name": "Actual", "isActive": True, "price": 15, "deliveryFee": 6},
            {"id": "older", "name": "Ejecutivo", "isActive": True, "price": 20,
             "serviceHours": {method: {"from": "11:00", "until": "16:00"} for method in ("mesa", "pickup", "delivery")},
             "extras": ["side", "sauce"],
             "carta": ["rice"],
             "courses": {"entrada": ["soup"], "fondo": ["main"], "bebida": ["juice", "tea"]}},
            {"id": "inactive", "name": "Inactivo", "isActive": False, "price": 10},
        ]
        self.items = [
            {"id": "soup", "name": "Sopa", "category": "entrada", "price": 7},
            {"id": "main", "name": "Guiso", "category": "fondo", "price": 18, "allowedExtras": ["side"]},
            {"id": "juice", "name": "Jugo", "price": 8, "category": "bebida", "surcharge": 3},
            {"id": "tea", "name": "Té", "price": 0, "category": "refresco", "surcharge": 2},
            {"id": "rice", "name": "Arroz", "price": 12, "category": "carta", "allowedExtras": ["side"]},
        ]
        self.extras = [
            {"id": "sauce", "name": "Salsa", "price": 1, "isGlobal": True},
            {"id": "side", "name": "Guarnición", "price": 2, "isGlobal": False},
            {"id": "private", "name": "Especial", "price": 3, "isGlobal": False},
            {"id": "off", "name": "Agotado", "price": 1, "isGlobal": True, "isActive": False},
        ]
        self.menu = {"menuId": "older", "qty": 1, "picks": {
            "entrada": "soup", "fondo": "main", "bebida": "juice",
        }}
        self.carta = {"itemId": "rice", "qty": 1}
        self.at = datetime(2026, 12, 12, 12, tzinfo=LIMA).timestamp()

    def price(self, **payload):
        return price_order(payload, self.menus, self.items, self.extras, at=self.at)

    def test_reprices_lines_and_delivery_without_mutating_input(self):
        payload = {
            "cartMenus": [{**self.menu, "name": "False", "price": 1,
                           "extras": [{"id": "side", "price": 0}]}],
            "cart": [{**self.carta, "price": 0, "lineTotal": 0, "bebida": "tea",
                      "extras": [{"id": "sauce", "name": "False", "price": 0}]}],
            "totals": {"total": 0},
            "checkout": {"deliveryMethod": "delivery", "granTotal": 0},
        }
        original = copy.deepcopy(payload)
        result = self.price(**payload)
        self.assertEqual(payload, original)
        self.assertEqual(result["cartMenus"][0]["name"], "Ejecutivo")
        self.assertEqual(result["cartMenus"][0]["price"], 25)
        self.assertEqual(result["cart"][0]["price"], 12)
        self.assertEqual(result["cart"][0]["lineTotal"], 15)
        self.assertEqual(result["cart"][0]["extras"], [{"id": "sauce", "name": "Salsa", "price": 1}])
        self.assertEqual(result["totals"], {
            "menusSubtotal": 25, "cartaSubtotal": 15, "subtotal": 40, "deliveryFee": 6, "total": 46,
        })
        self.assertEqual(result["checkout"]["granTotal"], 46)

    def test_free_delivery_at_threshold_based_on_current_menu(self):
        result = self.price(
            cartMenus=[self.menu, {**self.menu, "picks": {**self.menu["picks"], "bebida": ""}}],
            cart=[{**self.carta, "itemId": "rice"}],
        )
        self.assertEqual(result["totals"]["total"], 55)
        self.assertEqual(result["totals"]["deliveryFee"], 0)
        self.items[-1]["price"] = 15
        exact = self.price(cart=[{**self.carta, "qty": 3}])
        self.assertEqual(exact["totals"]["total"], 45)

    def test_configured_free_delivery_minimum_uses_the_combined_subtotal(self):
        payload = {"cartMenus": [self.menu], "cart": [self.carta]}
        for minimum, fee in [(0, 0), (35, 0), (35.01, 6)]:
            with self.subTest(minimum=minimum):
                result = price_order(
                    payload, self.menus, self.items, self.extras, at=self.at, free_delivery_minimum=minimum
                )
                self.assertEqual(result["totals"]["subtotal"], 35)
                self.assertEqual(result["totals"]["deliveryFee"], fee)

        with self.assertRaises(PriceChanged) as changed:
            price_order(
                {**payload, "checkout": {"deliveryMethod": "delivery", "expectedTotal": 35}},
                self.menus, self.items, self.extras, at=self.at, free_delivery_minimum=50,
            )
        self.assertEqual(changed.exception.total, 41)
        self.assertEqual(changed.exception.free_delivery_minimum, 50)

    def test_carta_uses_drink_price_before_surcharge_and_pickup_is_free(self):
        result = self.price(
            cart=[{**self.carta, "bebida": "juice", "qty": 2, "extras": [{"id": "side"}]}],
            checkout={"deliveryMethod": "pickup"},
        )
        self.assertEqual(result["totals"]["total"], 44)
        self.assertEqual(result["totals"]["deliveryFee"], 0)

    def test_drink_in_both_channels_uses_its_price_solo_and_surcharge_in_menu(self):
        self.items[2].update(menuType="ambos", price=4.5)
        regular = self.price(cart=[{"itemId": "juice", "qty": 2}], checkout={"deliveryMethod": "pickup"})
        self.assertEqual(regular["totals"]["total"], 9)
        menu = self.price(cartMenus=[self.menu], checkout={"deliveryMethod": "mesa"})
        self.assertEqual(menu["cartMenus"][0]["price"], 23)
        self.items[2]["freeAtTable"] = True
        table = self.price(cart=[{"itemId": "juice", "qty": 1}], checkout={"deliveryMethod": "mesa"})
        self.assertEqual(table["totals"]["total"], 0)
        with self.assertRaisesRegex(PricingError, "productos separados"):
            self.price(cart=[{"itemId": "juice", "qty": 1, "extras": [{"id": "sauce"}]}])

    def test_exclusive_channels_are_enforced(self):
        self.items[2]["menuType"] = "menu_diario"
        with self.assertRaisesRegex(PricingError, "Plato no disponible a la carta"):
            self.price(cart=[{"itemId": "juice", "qty": 1}])
        with self.assertRaisesRegex(PricingError, "Bebida no permitida"):
            self.price(cart=[{**self.carta, "bebida": "juice"}])
        self.items[2]["menuType"] = "carta"
        with self.assertRaisesRegex(PricingError, "selección de bebida"):
            self.price(cartMenus=[self.menu])
        self.assertEqual(self.price(cart=[{"itemId": "juice", "qty": 1}], checkout={"deliveryMethod": "pickup"})["totals"]["total"], 8)

    def test_delivery_defaults_and_requires_a_current_carta_selection(self):
        del self.menus[0]["deliveryFee"]
        self.assertEqual(self.price(cart=[self.carta])["totals"]["total"], 17)
        self.items[-1]["price"] = 39
        self.assertEqual(self.price(cart=[self.carta])["totals"]["total"], 44)
        self.menus = []
        with self.assertRaisesRegex(PricingError, "no está en la carta"):
            self.price(cart=[self.carta])

    def test_table_order_allows_no_customer_or_entrada_and_recalculates_total(self):
        result = self.price(
            cartMenus=[{**self.menu, "qty": 2, "picks": {"fondo": "main", "bebida": "juice"},
                        "extras": [{"id": "side", "price": 0}], "price": 1}],
            cart=[{**self.carta, "price": 0}],
            checkout={"deliveryMethod": "mesa", "granTotal": 0},
        )
        self.assertEqual(result["cartMenus"][0]["picks"]["entrada"], "")
        self.assertEqual(result["cartMenus"][0]["pickNames"], {"fondo": "Guiso", "bebida": "Jugo"})
        self.assertEqual(result["cartMenus"][0]["price"], 25)
        self.assertEqual(result["totals"]["deliveryFee"], 0)
        self.assertEqual(result["totals"]["total"], 62)
        self.assertEqual(result["checkout"]["granTotal"], 62)

    def test_table_order_allows_skipping_the_drink(self):
        menu = {**self.menu, "picks": {"fondo": "main"}}
        checkout = {"deliveryMethod": "mesa"}
        result = self.price(cartMenus=[menu], checkout=checkout)
        self.assertEqual(result["cartMenus"][0]["picks"], {"entrada": "", "fondo": "main", "bebida": ""})
        self.assertEqual(result["totals"]["total"], 20)
        with self.assertRaisesRegex(PricingError, "bebida"):
            self.price(cartMenus=[{**menu, "picks": {"fondo": "main", "bebida": "unknown"}}], checkout=checkout)
        self.items[2]["isActive"] = False
        self.assertEqual(self.price(cartMenus=[menu], checkout=checkout), result)

    def test_table_menu_drink_without_surcharge_is_included(self):
        self.items[2]["surcharge"] = 0
        result = self.price(cartMenus=[self.menu], checkout={"deliveryMethod": "mesa"})
        self.assertEqual(result["cartMenus"][0]["pickNames"]["bebida"], "Jugo")
        self.assertEqual(result["totals"]["total"], 20)

    def test_daily_drink_is_included_in_each_modality_and_alternatives_keep_their_surcharge(self):
        self.items.append({"id": "house", "name": "Hierbaluisa", "category": "bebida", "menuType": "ambos",
                           "price": 5, "surcharge": 2})
        self.menus[1]["defaultDrinkId"] = "house"
        self.menus[1]["courses"]["bebida"].append("house")
        included = {**self.menu, "picks": {**self.menu["picks"], "bebida": "house"}}
        for method in ("mesa", "pickup", "delivery"):
            with self.subTest(method=method):
                checkout = {"deliveryMethod": method}
                result = self.price(cartMenus=[included, self.menu], checkout=checkout)
                self.assertEqual([line["price"] for line in result["cartMenus"]], [20, 23])
                self.assertEqual(result["cartMenus"][0]["pickNames"]["bebida"], "Hierbaluisa")

        standalone = self.price(cart=[{"itemId": "house", "qty": 1}], checkout={"deliveryMethod": "pickup"})
        self.assertEqual(standalone["cart"][0]["price"], 5)
        self.items[-1]["soldOut"] = True
        with self.assertRaisesRegex(PricingError, "agotado"):
            self.price(cartMenus=[included], checkout={"deliveryMethod": "mesa"})

    def test_carta_only_offers_selected_dishes_and_drinks_with_a_free_house_drink(self):
        menu = self.menus[1]
        menu["defaultDrinkId"] = "tea"
        self.items[2]["menuType"] = "ambos"
        combo = {"id": "combo", "name": "Combo", "category": "fondo", "menuType": "carta", "price": 20}
        soda = {"id": "soda", "name": "Gaseosa", "category": "bebida", "menuType": "ambos", "price": 6}
        self.items.extend([combo, soda])
        self.assertEqual([item["id"] for item in public_menu(
            self.menus, self.items, self.extras, at=self.at,
        )["cart"]], ["rice", "juice"])

        for method in ("mesa", "pickup", "delivery"):
            with self.subTest(method=method):
                checkout = {"deliveryMethod": method}
                order = self.price(cart=[{**self.carta, "qty": 2, "bebida": "juice",
                                          "includedDrink": {"id": "soda", "name": "Gaseosa"}}], checkout=checkout)
                self.assertEqual(order["cart"][0]["includedDrink"], {"id": "tea", "name": self.items[3]["name"]})
                self.assertEqual(order["totals"]["subtotal"], 40)
                for line in ({"itemId": "combo", "qty": 1}, {"itemId": "soda", "qty": 1},
                             {**self.carta, "bebida": "soda"}):
                    with self.assertRaisesRegex(PricingError, "no está en la carta"):
                        self.price(cart=[line], checkout=checkout)

        self.items[3]["soldOut"] = True
        result = self.price(cart=[self.carta], checkout={"deliveryMethod": "pickup"})
        self.assertNotIn("includedDrink", result["cart"][0])
        self.assertEqual(result["totals"]["total"], 12)
        menu["carta"] = []
        self.assertEqual([item["id"] for item in public_menu(
            self.menus, self.items, self.extras, at=self.at,
        )["cart"]], ["juice"])

    def test_table_serves_menu_courses_separately_at_the_item_price(self):
        self.items[1]["tableUnitPrice"] = 11.5
        self.menus[1]["timePrices"] = {"mesa": {"before": "13:00", "earlyPrice": 13, "regularPrice": 15}}
        second = {**self.menu, "singleCourse": "fondo", "picks": {"fondo": "main"}, "qty": 2,
                  "extras": [{"id": "side", "price": 99}], "note": "  Sin cebolla  ", "price": 1}
        starter = {**self.menu, "singleCourse": "entrada", "picks": {"entrada": "soup"}}
        checkout = {"deliveryMethod": "mesa"}
        order = self.price(cartMenus=[second, starter], checkout=checkout)
        self.assertEqual(order["totals"]["total"], 34)
        self.assertEqual(order["cartMenus"][0]["price"], 13.5)
        self.assertEqual(order["cartMenus"][0]["note"], "Sin cebolla")
        self.assertNotIn("tableRate", order["cartMenus"][0])
        self.assertEqual(order["cartMenus"][1]["name"], "Sopa")
        with self.assertRaisesRegex(PricingError, "por separado"):
            self.price(cartMenus=[{**second, "picks": {"fondo": "main", "bebida": "juice"}}], checkout=checkout)
        self.items[0]["price"] = 0
        with self.assertRaisesRegex(PricingError, "no tiene precio"):
            self.price(cartMenus=[starter], checkout=checkout)

    def test_table_item_notes_are_validated_on_carta_and_menu(self):
        checkout = {"deliveryMethod": "mesa"}
        order = self.price(cart=[{**self.carta, "note": "Con aliño aparte"}], checkout=checkout)
        self.assertEqual(order["cart"][0]["note"], "Con aliño aparte")
        for key, line in (("cart", self.carta), ("cartMenus", self.menu)):
            with self.subTest(key=key), self.assertRaisesRegex(PricingError, "120 caracteres"):
                self.price(**{key: [{**line, "note": "a" * 121}]}, checkout=checkout)

    def test_web_portions_use_catalog_prices_and_keep_the_kitchen_indication(self):
        self.items[0]["tableUnitPrice"] = 5
        self.items[1]["tableUnitPrice"] = 11.5
        self.menus[1]["timePrices"] = {"pickup": {"before": "13:00", "earlyPrice": 13, "regularPrice": 15}}
        starter = {**self.menu, "singleCourse": "entrada", "picks": {"entrada": "soup"},
                   "price": 1, "note": "  Sin cebolla  "}
        main = {**self.menu, "singleCourse": "fondo", "picks": {"fondo": "main"},
                "extras": [{"id": "side", "price": 0}], "price": 1, "qty": 2}
        for method in ("pickup", "delivery"):
            with self.subTest(method=method):
                result = self.price(cartMenus=[starter, main], checkout={"deliveryMethod": method})
                self.assertEqual(result["totals"]["subtotal"], 47)
                self.assertEqual(result["cartMenus"][0]["note"], "Sin cebolla")
                self.assertEqual(result["cartMenus"][0]["name"], "Sopa")
                self.assertEqual(result["cartMenus"][1]["price"], 20)

        self.items[0]["price"] = 0
        with self.assertRaisesRegex(PricingError, "no tiene precio"):
            self.price(cartMenus=[starter], checkout={"deliveryMethod": "pickup"})
        with self.assertRaisesRegex(PricingError, "por separado"):
            self.price(cartMenus=[{**main, "picks": {"fondo": "main", "entrada": "soup"}}])
        with self.assertRaisesRegex(PricingError, "no pertenece"):
            self.price(cartMenus=[{**main, "picks": {"fondo": "rice"}}])

    def test_web_indications_are_validated_on_full_menus_and_carta(self):
        result = self.price(cartMenus=[{**self.menu, "note": "Con vinagreta"}],
                            cart=[{**self.carta, "note": " Aliño aparte "}])
        self.assertEqual(result["cartMenus"][0]["note"], "Con vinagreta")
        self.assertEqual(result["cart"][0]["note"], "Aliño aparte")
        for key, line in (("cart", self.carta), ("cartMenus", self.menu)):
            for invalid in ("a" * 121, {"invalid": True}):
                with self.subTest(key=key), self.assertRaisesRegex(PricingError, "120 caracteres"):
                    self.price(**{key: [{**line, "note": invalid}]})

    def test_table_pricing_uses_explicit_configuration_for_extras_and_drinks(self):
        self.extras[0]["name"] = "Ají adicional"
        self.items[2]["name"] = "Refresco adicional"
        menu = {**self.menu, "extras": [{"id": "sauce"}]}
        dish = {**self.carta, "bebida": "juice", "extras": [{"id": "sauce"}]}

        def by_method(method):
            return self.price(cartMenus=[menu], cart=[dish], checkout={"deliveryMethod": method})

        regular = by_method("mesa")
        self.assertEqual(regular["totals"]["total"], 45)
        self.assertEqual(regular["cartMenus"][0]["extras"][0]["price"], 1)
        self.extras[0]["freeAtTable"] = True
        self.items[2]["freeAtTable"] = True
        mesa = by_method("mesa")
        self.assertEqual(mesa["totals"]["total"], 32)
        self.assertEqual(mesa["cartMenus"][0]["extras"][0]["price"], 0)
        self.assertEqual(mesa["cart"][0]["extras"][0]["price"], 0)
        self.assertEqual(by_method("pickup")["totals"]["subtotal"], 45)
        self.assertEqual(by_method("delivery")["totals"]["subtotal"], 45)

        self.extras[0]["freeAtTable"] = False
        self.extras[1]["freeAtTable"] = True
        self.items[2]["freeAtTable"] = False
        menu["extras"].append({"id": "side"})
        self.assertEqual(by_method("mesa")["totals"]["total"], 45)
        self.assertEqual(by_method("pickup")["totals"]["subtotal"], 47)

    def test_extras_depend_on_the_planned_menu_and_order_method(self):
        self.menus[1]["extras"] = ["side", "private", "off"]
        self.extras[1]["channel"] = "takeout"
        self.extras[2]["channel"] = "mesa"
        self.extras[3]["disabledDates"] = ["2026-12-12"]
        self.items[-1]["allowedExtras"].append("sauce")

        for method, allowed in (("mesa", "private"), ("pickup", "side"), ("delivery", "side")):
            for key, line in (("cartMenus", self.menu), ("cart", self.carta)):
                with self.subTest(method=method, key=key):
                    checkout = {"deliveryMethod": method}
                    result = self.price(**{key: [{**line, "extras": [{"id": allowed}, {"id": "off"}]}]}, checkout=checkout)
                    self.assertEqual([extra["id"] for extra in result[key][0]["extras"]], [allowed, "off"])
                    for invalid in ("sauce", "side" if method == "mesa" else "private"):
                        with self.assertRaisesRegex(PricingError, "no está disponible"):
                            self.price(**{key: [{**line, "extras": [{"id": invalid}]}]}, checkout=checkout)

        alternative = {**self.menus[1], "id": "alt", "extras": ["sauce"]}
        self.menus.append(alternative)
        order = self.price(cart=[{**self.carta, "extras": [{"id": "sauce"}]}], checkout={"deliveryMethod": "mesa"})
        self.assertEqual(order["cart"][0]["extras"][0]["id"], "sauce")
        with self.assertRaisesRegex(PricingError, "no está disponible"):
            self.price(cartMenus=[{**self.menu, "extras": [{"id": "sauce"}]}], checkout={"deliveryMethod": "mesa"})
        alternative["serviceHours"] = {"mesa": {"from": "14:00", "until": "16:00"}}
        with self.assertRaisesRegex(PricingError, "no está disponible"):
            self.price(cart=[{**self.carta, "extras": [{"id": "sauce"}]}], checkout={"deliveryMethod": "mesa"})

        catalog = public_menu(self.menus[:2], self.items, self.extras, at=self.at)
        self.assertEqual(catalog["menus"][0]["extraIds"], ["private", "off"])
        self.assertEqual(catalog["cartaExtraIds"], ["private", "off"])
        self.assertEqual({extra["id"] for extra in catalog["extras"]}, {"off", "private"})

    def test_preserves_configured_zero_delivery(self):
        self.menus[0]["deliveryFee"] = 0
        self.assertEqual(self.price(cart=[self.carta])["totals"]["total"], 12)

    def test_rejects_invalid_quantities_for_both_line_types(self):
        for qty in (0, 21, -1, 1.2, 2.0, "2", True, None):
            with self.subTest(qty=qty):
                with self.assertRaises(PricingError):
                    self.price(cartMenus=[{**self.menu, "qty": qty}])
                with self.assertRaises(PricingError):
                    self.price(cart=[{**self.carta, "qty": qty}])
        self.assertEqual(self.price(cart=[{**self.carta, "qty": 20}])["totals"]["total"], 240)

    def test_rejects_invalid_orders(self):
        invalid = [
            {},
            {"cartMenus": [{**self.menu, "menuId": "unknown"}]},
            {"cartMenus": [{**self.menu, "menuId": "inactive"}]},
            {"cartMenus": [{**self.menu, "picks": {**self.menu["picks"], "fondo": "rice"}}]},
            {"cartMenus": [{**self.menu, "picks": {"fondo": "main"}}]},
            {"cartMenus": [{**self.menu, "extras": [{"id": "private"}]}]},
            {"cart": [{"itemId": "unknown", "qty": 1}]},
            {"cart": [{"itemId": "main", "qty": 1}]},
            {"cart": [{**self.carta, "bebida": "soup"}]},
            {"cart": [{**self.carta, "bebida": "unknown"}]},
            {"cart": [{**self.carta, "extras": [{"id": "unknown"}]}]},
            {"cart": [{**self.carta, "extras": [{"id": "off"}]}]},
            {"cart": [{**self.carta, "extras": [{"id": "private"}]}]},
            {"cart": [{**self.carta, "extras": [{"id": "sauce"}, {"id": "sauce"}]}]},
            {"cart": [self.carta], "checkout": {"deliveryMethod": "other"}},
        ]
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(PricingError):
                self.price(**payload)

    def test_rejects_missing_catalog_item_even_if_its_id_is_in_menu(self):
        self.items = [item for item in self.items if item["id"] != "soup"]
        with self.assertRaises(PricingError):
            self.price(cartMenus=[self.menu])
