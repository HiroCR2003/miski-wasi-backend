import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.routers import admin_catalog


class MenuActivationTest(unittest.IsolatedAsyncioTestCase):
    async def test_updates_only_the_publication_of_the_selected_menu_today(self):
        today = "2026-12-12"
        collection = SimpleNamespace(update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)))
        with patch.object(admin_catalog, "today_str_lima", return_value=today), patch.object(
            admin_catalog, "col_menus", return_value=collection
        ), patch.object(admin_catalog.time, "time", return_value=12345):
            result = await admin_catalog.set_menu_active(
                admin_catalog.SetMenuActiveIn(id="menu-1", date=today, isActive=True)
            )

        collection.update_one.assert_awaited_once_with(
            {"id": "menu-1", "date": today}, {"$set": {"isActive": True, "updatedAt": 12345}}
        )
        self.assertTrue(result["isActive"])

    async def test_rejects_a_stale_list_before_touching_the_database(self):
        with patch.object(admin_catalog, "today_str_lima", return_value="2026-12-13"), patch.object(
            admin_catalog, "col_menus"
        ) as collection:
            with self.assertRaises(HTTPException) as raised:
                await admin_catalog.set_menu_active(
                    admin_catalog.SetMenuActiveIn(id="menu-1", date="2026-12-12", isActive=False)
                )
        self.assertEqual(raised.exception.status_code, 409)
        collection.assert_not_called()

    async def test_returns_not_found_when_the_menu_no_longer_exists(self):
        collection = SimpleNamespace(update_one=AsyncMock(return_value=SimpleNamespace(matched_count=0)))
        with patch.object(admin_catalog, "col_menus", return_value=collection):
            with self.assertRaises(HTTPException) as raised:
                await admin_catalog.set_menu_active(admin_catalog.SetMenuActiveIn(id="removed", isActive=True))
        self.assertEqual(raised.exception.status_code, 404)
