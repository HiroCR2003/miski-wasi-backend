import unittest
from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch

from fastapi import BackgroundTasks, HTTPException
from pymongo.errors import DuplicateKeyError

from app.routers import staff_catalog
from app.services import dish_stock
from app.services.menu_rates import LIMA
from app.services.pricing import PricingError, price_order
from app.services.table_orders import public_menu


class DishStockTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_flag_and_reactivation_record_the_responsible_staff(self):
        actor = {"staffId": "mozo-1", "name": "Ana"}
        admin = {"staffId": "admin-1", "name": "Rocío"}
        day = "2026-12-12"
        stock = Mock(insert_one=AsyncMock(), find_one_and_update=AsyncMock(return_value={"revision": 2}))
        with patch.object(dish_stock, "col_dish_stock", return_value=stock):
            first = await dish_stock.change_dish_stock(day, "pollo", 0, True, True, actor, 1)
            self.assertEqual(first["history"][0]["actor"], actor)
            self.assertTrue(first["showSoldOut"])
            stock.insert_one.side_effect = DuplicateKeyError("already written")
            with self.assertRaises(dish_stock.DishStockConflict):
                await dish_stock.change_dish_stock(day, "pollo", 0, True, False, actor, 2)
            await dish_stock.change_dish_stock(day, "pollo", 1, False, True, admin, 3)
            query, update = stock.find_one_and_update.call_args.args
            self.assertEqual(query, {"_id": f"{day}:pollo", "revision": 1})
            self.assertEqual(update["$push"]["history"]["actor"], admin)
            self.assertFalse(update["$set"]["soldOut"])
            stock.find_one_and_update.return_value = None
            with self.assertRaises(dish_stock.DishStockConflict):
                await dish_stock.change_dish_stock(day, "pollo", 1, True, False, actor, 4)

    async def test_default_is_visible_and_confirmation_cannot_overwrite_a_previous_day(self):
        at = datetime(2026, 12, 12, 12, tzinfo=LIMA)
        actor = {"staffId": "mozo-1", "name": "Ana", "role": "mozo"}
        collection = Mock(find_one=AsyncMock(return_value={"_id": "pollo", "name": "Pollo al horno"}))
        update = AsyncMock(return_value={"revision": 1, "soldOut": True, "history": [{"soldOut": True}]})
        with (patch.object(staff_catalog, "datetime", Mock(now=Mock(return_value=at))),
              patch.object(staff_catalog, "col_items", return_value=collection),
              patch.object(staff_catalog, "change_dish_stock", update),
              patch.object(staff_catalog.manager, "broadcast", AsyncMock()) as broadcast):
            request = staff_catalog.DishStockIn(date="2026-12-12", revision=0, soldOut=True)
            tasks = BackgroundTasks()
            await staff_catalog.update_availability("pollo", request, tasks, actor)
            self.assertEqual(update.call_args.args[3:6], (True, True, {"staffId": "mozo-1", "name": "Ana"}))
            request.date = "2026-12-11"
            with self.assertRaises(HTTPException) as ctx:
                await staff_catalog.update_availability("pollo", request, tasks, actor)
            self.assertEqual(ctx.exception.status_code, 409)
            self.assertEqual(update.await_count, 1)
            await tasks()
            broadcast.assert_awaited_once_with({
                "type": "dish_availability_changed", "itemId": "pollo",
                "name": "Pollo al horno", "staffName": "Ana", "becameSoldOut": True,
            })

    async def test_visibility_changes_and_reactivation_refresh_without_repeating_the_sold_out_alert(self):
        day = "2026-12-12"
        at = datetime(2026, 12, 12, 12, tzinfo=LIMA)
        actor = {"staffId": "mozo-1", "name": "Ana"}
        collection = Mock(find_one=AsyncMock(return_value={"_id": "pollo", "name": "Pollo al horno"}))
        update = AsyncMock(side_effect=[
            {"soldOut": True, "history": [{"soldOut": True}, {"soldOut": True}]},
            {"soldOut": False, "history": [{"soldOut": True}, {"soldOut": False}]},
        ])
        with (patch.object(staff_catalog, "datetime", Mock(now=Mock(return_value=at))),
              patch.object(staff_catalog, "col_items", return_value=collection),
              patch.object(staff_catalog, "change_dish_stock", update),
              patch.object(staff_catalog.manager, "broadcast", AsyncMock()) as broadcast):
            tasks = BackgroundTasks()
            await staff_catalog.update_availability("pollo", staff_catalog.DishStockIn(
                date=day, revision=1, soldOut=True, showSoldOut=False,
            ), tasks, actor)
            await staff_catalog.update_availability("pollo", staff_catalog.DishStockIn(
                date=day, revision=2, soldOut=False,
            ), tasks, actor)
            await tasks()
        self.assertEqual(broadcast.await_count, 2)
        self.assertTrue(all(not call.args[0]["becameSoldOut"] for call in broadcast.await_args_list))


class DishStockCatalogTests(unittest.TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 12, 12, tzinfo=LIMA).timestamp()
        self.menu = {"id": "menu", "name": "Menú", "price": 15, "isActive": True, "courses": {"fondo": ["pollo"]},
                     "carta": ["pollo"], "serviceHours": {
                         method: {"from": "11:00", "until": "13:00"} for method in ("mesa", "pickup", "delivery")
                     }}
        self.dish = {"id": "pollo", "name": "Pollo al horno", "price": 20, "menuType": "ambos",
                     "soldOut": True, "showSoldOut": True}

    def test_menu_and_carta_marks_the_dish_without_audit_metadata_or_hides_it(self):
        visible = public_menu([self.menu], [self.dish], [], at=self.at)
        self.assertTrue(visible["menus"][0]["courses"]["fondo"][0]["soldOut"])
        self.assertTrue(visible["cart"][0]["soldOut"])
        self.assertNotIn("showSoldOut", visible["cart"][0])
        hidden = public_menu([self.menu], [{**self.dish, "showSoldOut": False}], [], at=self.at)
        self.assertEqual(hidden["cart"], [])
        self.assertEqual(hidden["menus"][0]["courses"]["fondo"], [])
        self.assertTrue(hidden["menus"][0]["hasMainCourse"])

    def test_price_order_rejects_sold_out_items_even_if_they_were_added_earlier(self):
        menu = {"menuId": "menu", "picks": {"fondo": "pollo"}, "qty": 1}
        carta = {"itemId": "pollo", "qty": 1}
        payloads = ({"cartMenus": [menu]}, {"cart": [carta]})
        for method in ("mesa", "pickup", "delivery"):
            for payload in payloads:
                with self.subTest(method=method, payload=payload):
                    with self.assertRaisesRegex(PricingError, "Pollo al horno está agotado"):
                        price_order({**payload, "checkout": {"deliveryMethod": method}},
                                    [self.menu], [self.dish], [], at=self.at)
