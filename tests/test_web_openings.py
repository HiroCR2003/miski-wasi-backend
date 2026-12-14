import unittest
from copy import deepcopy
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from fastapi import Response

from app.routers import catalog
from app.services import catalog_service
from app.services.menu_rates import LIMA


class WebOpeningsTest(unittest.IsolatedAsyncioTestCase):
    today = "2026-12-13"
    tomorrow = "2026-12-14"

    @staticmethod
    def at(day, clock):
        return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=LIMA)

    def setUp(self):
        self.menus = []
        self.stock = {}
        self.paused = set()
        collection = MagicMock(find=self.find_menus, distinct=AsyncMock(side_effect=self.find_dates))
        self.enterContext(patch.object(catalog_service, "col_menus", return_value=collection))
        self.enterContext(patch.object(catalog_service, "col_items", return_value=MagicMock(find=self.find_items)))
        for module in (catalog, catalog_service):
            self.enterContext(patch.object(module, "daily_dish_stock", AsyncMock(side_effect=lambda day: self.stock.get(day, {}))))
            self.enterContext(patch.object(module, "delivery_enabled", AsyncMock(side_effect=lambda day: day not in self.paused)))
        self.enterContext(patch.object(catalog, "get_free_delivery_minimum", AsyncMock(return_value=None)))

    @staticmethod
    def cursor(documents):
        cursor = MagicMock()
        cursor.sort.return_value = cursor
        cursor.to_list = AsyncMock(return_value=documents)
        cursor.__aiter__.return_value = documents
        return cursor

    def find_dates(self, field, query):
        return list({menu[field] for menu in self.menus if menu["isActive"] and menu[field] >= query["date"]["$gte"]})

    def find_menus(self, query, projection):
        return self.cursor([deepcopy(menu) for menu in self.menus if menu["isActive"] and menu["date"] == query["date"]])

    def find_items(self, query, projection):
        items = [{"id": "pollo", "menuType": "menu_diario"}, {"id": "combo", "menuType": "carta"}]
        return self.cursor([item for item in items if item["id"] in query["id"]["$in"]])

    def menu(self, day, *, item="pollo", active=True, **start_times):
        return {
            "date": day, "isActive": active, "courses": {"fondo": [item]},
            "serviceHours": {method: {"from": start, "until": "16:00"} for method, start in start_times.items()},
        }

    async def availability(self, clock):
        now = self.at(self.today, clock)
        response = Response()
        with patch.object(catalog, "datetime", Mock(now=Mock(return_value=now))):
            data = await catalog.get_delivery_availability(response)
        self.assertEqual(data["serverTime"], now.timestamp())
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        return data

    async def test_opens_later_today_at_earliest_enabled_channel_on_first_day(self):
        self.menus = [
            self.menu(self.today, pickup="13:00"),
            self.menu(self.today, pickup="12:00", delivery="11:00"),
            self.menu(self.tomorrow, pickup="08:00"),
        ]
        data = await self.availability("10:00")
        timestamp = self.at(self.today, "11:00").timestamp()
        self.assertEqual(data["nextMenuAt"], timestamp)
        self.assertEqual(data["nextCartaAt"], timestamp)
        self.assertIsNone(data["nextMenuCloseAt"])
        self.assertIsNone(data["nextCartaCloseAt"])

    async def test_opens_another_day_and_respects_that_days_delivery_pause(self):
        self.paused.add(self.tomorrow)
        self.menus = [self.menu(self.tomorrow, pickup="12:00", delivery="10:00")]
        data = await self.availability("09:00")
        timestamp = self.at(self.tomorrow, "12:00").timestamp()
        self.assertEqual(data["nextMenuAt"], timestamp)
        self.assertEqual(data["nextCartaAt"], timestamp)

    async def test_no_menus_returns_null_transitions(self):
        data = await self.availability("09:00")
        for key in ("nextMenuAt", "nextMenuCloseAt", "nextCartaAt", "nextCartaCloseAt"):
            self.assertIsNone(data[key])

    async def test_open_menus_report_the_earliest_close(self):
        self.menus = [self.menu(self.today, pickup="09:00", delivery="09:00")]
        self.menus[0]["serviceHours"]["delivery"]["until"] = "12:00"
        data = await self.availability("09:00")
        timestamp = self.at(self.today, "12:00").timestamp()
        self.assertIsNone(data["nextMenuAt"])
        self.assertIsNone(data["nextCartaAt"])
        self.assertEqual(data["nextMenuCloseAt"], timestamp)
        self.assertEqual(data["nextCartaCloseAt"], timestamp)
        self.assertEqual(data["availableMethods"], ["delivery", "pickup"])

    async def test_ignores_inactive_menus_ineligible_options_and_mesa_only(self):
        self.menus = [
            self.menu(self.today, active=False, pickup="10:00"),
            self.menu(self.today, item="combo", pickup="11:00"),
            self.menu(self.today, mesa="12:00"),
        ]
        data = await self.availability("09:00")
        self.assertIsNone(data["nextMenuAt"])
        self.assertIsNone(data["nextCartaAt"])

    async def test_carta_uses_explicit_hours_and_its_existing_stock_rule(self):
        self.menus = [
            {**self.menu(self.today), "visibleFrom": "10:00"},
            self.menu(self.tomorrow, pickup="12:00"),
        ]
        data = await self.availability("09:00")
        self.assertEqual(data["nextMenuAt"], self.at(self.today, "10:00").timestamp())
        self.assertEqual(data["nextCartaAt"], self.at(self.tomorrow, "12:00").timestamp())

        self.menus = [self.menu(self.today, pickup="11:00")]
        self.stock[self.today] = {"pollo": {"soldOut": True, "showSoldOut": False}}
        data = await self.availability("09:00")
        self.assertIsNone(data["nextMenuAt"])
        self.assertEqual(data["nextCartaAt"], self.at(self.today, "11:00").timestamp())
