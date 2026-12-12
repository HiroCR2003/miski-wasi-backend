import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from app.routers import admin_catalog


class BulkDishPricesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.main = {"_id": "mongo-a", "id": "a", "category": "fondo", "menuType": "menu_diario", "price": 13}
        self.other = {**self.main, "_id": "mongo-b", "id": "b", "tableUnitPrice": 12}
        self.drink = {"_id": "mongo-c", "id": "c", "category": "refresco", "menuType": "menu_diario", "price": 0}

    @staticmethod
    def payload(**overrides):
        return admin_catalog.BulkDishPriceIn(**{
            "category": "fondo", "field": "price", "price": 15,
            "items": [{"id": "a", "expectedPrice": 13}], **overrides,
        })

    @staticmethod
    def collection(dishes, matched=1, after=None):
        reads = [SimpleNamespace(to_list=AsyncMock(return_value=dishes))]
        if after is not None:
            reads.append(SimpleNamespace(to_list=AsyncMock(return_value=after)))
        return SimpleNamespace(find=Mock(side_effect=reads), update_many=AsyncMock(
            return_value=SimpleNamespace(matched_count=matched)))

    async def test_only_selected_prices_are_updated(self):
        collection = self.collection([self.main])
        with patch.object(admin_catalog, "col_items", return_value=collection):
            result = await admin_catalog.change_dish_prices(self.payload())

        self.assertEqual(result, {"updatedIds": ["a"], "skippedIds": []})
        collection.find.assert_called_once_with({"id": {"$in": ["a"]}})
        where, update = collection.update_many.await_args.args
        self.assertEqual(where, {"$or": [self.main]})
        self.assertGreater(update["$set"].pop("updatedAt"), 0)
        self.assertEqual(update, {"$set": {"price": 15}})
        self.assertEqual(collection.update_many.await_args.kwargs, {})

    async def test_table_prices_preview_the_fallback_and_skip_an_equal_effective_price(self):
        collection = self.collection([self.main, self.other])
        payload = self.payload(field="tableUnitPrice", price=13, items=[
            {"id": "a", "expectedPrice": 13}, {"id": "b", "expectedPrice": 12},
        ])
        with patch.object(admin_catalog, "col_items", return_value=collection):
            result = await admin_catalog.change_dish_prices(payload)

        self.assertEqual(result["updatedIds"], ["b"])
        where, update = collection.update_many.await_args.args
        self.assertEqual(where, {"$or": [self.other]})
        self.assertEqual(update["$set"]["tableUnitPrice"], 13)
        self.assertNotIn("price", update["$set"])

    async def test_rejects_out_of_scope_or_stale_selections_before_writing(self):
        for dish, payload, status in (
            (self.main, self.payload(category="entrada"), 422),
            (self.main, self.payload(items=[{"id": "a", "expectedPrice": 11}]), 409),
            (self.drink, self.payload(category="bebida", items=[{"id": "c", "expectedPrice": None}]), 422),
            ({**self.drink, "menuType": "ambos"}, self.payload(category="bebida", field="tableUnitPrice",
                items=[{"id": "c", "expectedPrice": None}]), 422),
        ):
            with self.subTest(category=payload.category, field=payload.field):
                collection = self.collection([dish])
                with patch.object(admin_catalog, "col_items", return_value=collection), self.assertRaises(HTTPException) as exc:
                    await admin_catalog.change_dish_prices(payload)
                self.assertEqual(exc.exception.status_code, status)
                collection.update_many.assert_not_awaited()

    async def test_reports_a_concurrent_change_without_retrying_over_a_new_price(self):
        collection = self.collection([self.main, self.other], matched=1, after=[
            {**self.main, "price": 15}, {**self.other, "price": 17},
        ])
        payload = self.payload(items=[{"id": "a", "expectedPrice": 13}, {"id": "b", "expectedPrice": 13}])
        with patch.object(admin_catalog, "col_items", return_value=collection):
            result = await admin_catalog.change_dish_prices(payload)

        self.assertEqual(result, {"updatedIds": ["a"], "skippedIds": ["b"]})
        collection.update_many.assert_awaited_once()

    def test_rejects_an_unfiltered_update_duplicate_ids_and_invalid_price(self):
        for invalid in (
            {"category": "todos"}, {"price": 15.005}, {"price": 0}, {"price": float("inf")}, {"price": True},
            {"items": [{"id": "a", "expectedPrice": 13}] * 2},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.payload(**invalid)
