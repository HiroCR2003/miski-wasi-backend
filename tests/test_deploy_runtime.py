import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app import main
from app.core.config import settings
from app.core.cors import allowed_origins
from app.routers import orders


class DeployRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def test_cors_defaults_and_explicit_override(self):
        with patch.multiple(settings, APP_ENV="dev", CORS_ORIGINS=None):
            self.assertIn("http://localhost:5173", allowed_origins())
        with patch.multiple(settings, APP_ENV="production", CORS_ORIGINS=None):
            self.assertEqual(allowed_origins(), ["https://miski-wasi.web.app", "https://miski-wasi.firebaseapp.com"])
        with patch.object(settings, "CORS_ORIGINS", " https://example.com, ,https://example.org "):
            self.assertEqual(allowed_origins(), ["https://example.com", "https://example.org"])

    async def test_websocket_checks_origin_before_session_lookup(self):
        socket = Mock(headers={"origin": "https://other.example"}, query_params={"token": "test"},
                      accept=AsyncMock(), close=AsyncMock())
        with (patch.object(settings, "CORS_ORIGINS", "https://miski-wasi.web.app"),
              patch.object(orders, "get_session", AsyncMock(return_value=None)) as session):
            await orders.websocket_orders_endpoint(socket)
            socket.close.assert_awaited_once_with(code=1008)
            socket.accept.assert_not_awaited()
            session.assert_not_awaited()

            socket.headers["origin"] = "https://miski-wasi.web.app"
            await orders.websocket_orders_endpoint(socket)
            session.assert_awaited_once_with("test")
            socket.accept.assert_awaited_once()

    async def test_lifespan_awaits_cancelled_tasks_before_closing_mongo(self):
        stopped = []

        async def periodic(name):
            try:
                await asyncio.Future()
            finally:
                stopped.append(name)

        with (patch.object(main, "periodic_image_cleanup", new=lambda: periodic("images")),
              patch.object(main, "periodic_order_reminders", new=lambda: periodic("orders")),
              patch.object(main, "close_client", side_effect=lambda: self.assertCountEqual(stopped, ["images", "orders"]))
              as close):
            async with main.lifespan(main.app):
                await asyncio.sleep(0)
            close.assert_called_once()
