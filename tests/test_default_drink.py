import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.routers import admin_catalog
from app.services.table_orders import public_menu


class DefaultDrinkTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.drink = {"id": "house", "name": "Cedrón", "category": "refresco", "menuType": "menu_diario", "surcharge": 2}
        self.soda = {"id": "soda", "name": "Inca Kola", "category": "bebida", "menuType": "ambos", "surcharge": 5, "price": 6}

    async def test_saves_default_first_even_when_only_alternatives_are_listed(self):
        items = SimpleNamespace(find_one=AsyncMock(return_value=self.drink))
        menus = SimpleNamespace(find_one_and_update=AsyncMock())
        with patch.object(admin_catalog, "col_items", return_value=items), patch.object(admin_catalog, "col_menus", return_value=menus):
            for drinks in (["soda"], ["soda", "house"]):
                await admin_catalog.save_catalog_menu(admin_catalog.PublishMenuIn(
                    id="menu", price=15, defaultDrinkId="house", courses={"bebida": drinks, "fondo": ["main"]},
                ))
                document = menus.find_one_and_update.await_args.args[1]["$set"]
                self.assertEqual(document["defaultDrinkId"], "house")
                self.assertEqual(document["courses"], {"bebida": ["house", "soda"], "fondo": ["main"]})

    async def test_rejects_a_default_that_cannot_be_offered_as_a_menu_drink(self):
        for item in (None, {**self.drink, "category": "fondo"}, {**self.drink, "menuType": "carta"},
                     {**self.drink, "isActive": False}):
            with self.subTest(item=item), patch.object(admin_catalog, "col_items") as items, patch.object(admin_catalog, "col_menus") as menus:
                items.return_value.find_one = AsyncMock(return_value=item)
                with self.assertRaises(HTTPException) as exc:
                    await admin_catalog.save_catalog_menu(admin_catalog.PublishMenuIn(price=15, defaultDrinkId="house"))
                self.assertEqual(exc.exception.status_code, 422)
                menus.assert_not_called()

    def test_qr_catalog_identifies_the_default_and_keeps_prices_and_availability(self):
        menu = {"id": "menu", "name": "Menú del día", "price": 15, "courses": {"bebida": ["house", "soda"]}, "defaultDrinkId": "house"}
        catalog = public_menu([menu], [self.drink, self.soda], [])
        result = catalog["menus"][0]
        self.assertEqual(result["defaultDrinkId"], "house")
        self.assertEqual([(drink["id"], drink["surcharge"]) for drink in result["courses"]["bebida"]],
                         [("house", 0), ("soda", 5)])

        unavailable = public_menu([menu], [{**self.drink, "soldOut": True, "showSoldOut": False}, self.soda], [])
        result = unavailable["menus"][0]
        self.assertEqual(result["defaultDrinkId"], "house")
        self.assertEqual([drink["id"] for drink in result["courses"]["bebida"]], ["soda"])
