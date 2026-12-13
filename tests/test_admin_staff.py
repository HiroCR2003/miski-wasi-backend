import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from app.core import admin_auth
from app.routers import admin_staff


class DeleteStaffTests(unittest.IsolatedAsyncioTestCase):
    async def test_deleting_another_account_invalidates_its_session(self):
        token = "a" * 43
        session = {"staffId": "waiter", "role": "mozo", "authVersion": "v1"}
        collection = Mock(
            delete_one=AsyncMock(return_value=Mock(deleted_count=1)),
            find_one=AsyncMock(side_effect=[{"name": "Mozo"}, None]),
        )
        sessions = Mock(find_one=AsyncMock(return_value=session))
        with (
            patch.object(admin_staff, "col_staff", return_value=collection),
            patch.object(admin_auth, "col_staff", return_value=collection),
            patch.object(admin_auth, "col_sessions", return_value=sessions),
        ):
            self.assertIsNotNone(await admin_auth.get_session(token))
            await admin_staff.delete_staff("waiter", session={"staffId": "admin"})
            self.assertIsNone(await admin_auth.get_session(token))
        collection.delete_one.assert_awaited_once_with({"id": "waiter"})

    async def test_admin_cannot_delete_the_account_they_are_using(self):
        with patch.object(admin_staff, "col_staff") as collection:
            with self.assertRaises(HTTPException) as error:
                await admin_staff.delete_staff("admin", session={"staffId": "admin"})
        self.assertEqual(error.exception.status_code, 409)
        collection.assert_not_called()

    async def test_repeated_deletion_returns_not_found(self):
        collection = Mock(delete_one=AsyncMock(return_value=Mock(deleted_count=0)))
        with patch.object(admin_staff, "col_staff", return_value=collection):
            with self.assertRaises(HTTPException) as error:
                await admin_staff.delete_staff("waiter", session={"staffId": "admin"})
        self.assertEqual(error.exception.status_code, 404)
