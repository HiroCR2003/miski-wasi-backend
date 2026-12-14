import asyncio
import json
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call, patch

from pymongo.errors import AutoReconnect, ConnectionFailure, NetworkTimeout, ServerSelectionTimeoutError

from app import main
from app.core.config import Settings, settings
from app.core.cors import allowed_origins
from app.db import mongo
from app.routers import catalog, orders

ROOT = Path(__file__).resolve().parents[1]
STARTUP_PROBE = (
    "--startup-probe=httpGet.path=/api/health/ready,httpGet.port=8080,"
    "periodSeconds=2,timeoutSeconds=2,failureThreshold=60"
)


async def get(path, origin=None):
    # Recorre FastAPI y su middleware sin abrir sockets ni usar httpx.
    headers = [(b"origin", origin.encode())] if origin else []
    send = AsyncMock()
    await main.app(
        {"type": "http", "method": "GET", "path": path, "headers": headers, "query_string": b""},
        AsyncMock(return_value={"type": "http.request"}),
        send,
    )
    start, body = (entry.args[0] for entry in send.await_args_list)
    return start["status"], dict(start["headers"]), json.loads(body["body"])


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

        with (patch.object(main, "warmup", new=lambda: periodic("mongo")),
              patch.object(main, "periodic_image_cleanup", new=lambda: periodic("images")),
              patch.object(main, "periodic_order_reminders", new=lambda: periodic("orders")),
              patch.object(main, "close_client",
                           side_effect=lambda: self.assertCountEqual(stopped, ["mongo", "images", "orders"])) as close):
            async with main.lifespan(main.app):
                await asyncio.sleep(0)
                close.assert_not_called()
            close.assert_called_once()

    async def test_liveness_does_not_ping_mongo(self):
        with patch.object(main, "ping", new_callable=AsyncMock) as ping:
            for path in ("/health", "/api/health"):
                status, _, body = await get(path)
                self.assertEqual((status, body), (200, {"ok": True}))
            ping.assert_not_awaited()

    async def test_readiness_pings_mongo_and_alias_is_hidden(self):
        with patch.object(main, "ping", new_callable=AsyncMock) as ping:
            for path in ("/api/health/ready", "/health/ready"):
                status, _, body = await get(path)
                self.assertEqual((status, body), (200, {"status": "ok"}))
            self.assertEqual(ping.await_count, 2)
        paths = main.app.openapi()["paths"]
        self.assertIn("/api/health/ready", paths)
        self.assertNotIn("/health/ready", paths)

    async def test_readiness_hides_mongo_error(self):
        failure = ServerSelectionTimeoutError("mongodb+srv://secret@private.example")
        with patch.object(main, "ping", side_effect=failure):
            status, _, body = await get("/api/health/ready")
        self.assertEqual((status, body), (503, {"status": "unavailable"}))

    async def test_readiness_times_out_a_stalled_ping(self):
        async def stall(_):
            await asyncio.Future()

        command = AsyncMock(side_effect=stall)
        with (patch.object(mongo, "PING_TIMEOUT_SECONDS", 0.01),
              patch.object(mongo, "get_client", return_value=Mock(admin=Mock(command=command)))):
            status, _, body = await asyncio.wait_for(get("/api/health/ready"), timeout=1)
        self.assertEqual((status, body), (503, {"status": "unavailable"}))
        command.assert_awaited_once_with("ping")

    async def test_connection_errors_return_safe_503_with_cors(self):
        origin = allowed_origins()[0]
        for error_type in (ServerSelectionTimeoutError, AutoReconnect, NetworkTimeout, ConnectionFailure):
            with (self.subTest(error=error_type),
                  patch.object(catalog.svc, "get_extras", side_effect=error_type("private.example")),
                  self.assertLogs(main.__name__, level="WARNING") as logs):
                status, headers, body = await get("/api/extras", origin)
                self.assertEqual(status, 503)
                self.assertEqual(body, {"detail": "El servicio se está iniciando. Intenta de nuevo en unos segundos."})
                self.assertEqual(headers[b"retry-after"], b"5")
                self.assertEqual(headers[b"access-control-allow-origin"], origin.encode())
                self.assertIn(b"Retry-After", headers[b"access-control-expose-headers"])
                self.assertEqual(len(logs.records), 1)
                self.assertNotIn("private.example", logs.output[0])
                self.assertIsNone(logs.records[0].exc_info)

    def test_motor_client_uses_configured_timeout_options(self):
        timeouts = {
            "MONGO_SERVER_SELECTION_TIMEOUT_MS": 5000,
            "MONGO_CONNECT_TIMEOUT_MS": 5000,
            "MONGO_SOCKET_TIMEOUT_MS": 20000,
        }
        for field, default in timeouts.items():
            self.assertEqual(Settings.model_fields[field].default, default)

        with (patch.object(mongo, "client", None),
              patch.multiple(settings, MONGO_URI="mongodb://example.invalid",
                             **{field: value + 1 for field, value in timeouts.items()}),
              patch.object(mongo, "AsyncIOMotorClient") as factory):
            self.assertIs(mongo.get_client(), factory.return_value)
            self.assertIs(mongo.get_client(), factory.return_value)
            factory.assert_called_once_with(
                "mongodb://example.invalid",
                serverSelectionTimeoutMS=5001,
                connectTimeoutMS=5001,
                socketTimeoutMS=20001,
            )

    async def test_mongo_warmup_retries_and_stops_after_ping_succeeds(self):
        failures = [AutoReconnect("private.example")] * 6
        with (patch.object(mongo, "ping", side_effect=[*failures, None]) as ping,
              patch.object(mongo.asyncio, "sleep", new_callable=AsyncMock) as sleep,
              self.assertLogs(mongo.logger.name, level="INFO") as logs):
            await mongo.warmup()
        self.assertEqual(ping.await_count, 7)
        self.assertEqual(sleep.await_args_list, [call(delay) for delay in (0.5, 1, 2, 4, 5, 5)])
        self.assertEqual(len(logs.records), 1)
        self.assertIn("respondió al ping inicial", logs.output[0])

    async def test_mongo_warmup_stops_at_deadline(self):
        async def stall():
            await asyncio.Future()

        with (patch.object(mongo, "WARMUP_TIMEOUT_SECONDS", 0.01),
              patch.object(mongo, "ping", side_effect=stall) as ping,
              self.assertLogs(mongo.logger.name, level="WARNING") as logs):
            await asyncio.wait_for(mongo.warmup(), timeout=1)
        ping.assert_awaited_once()
        self.assertEqual(len(logs.records), 1)
        self.assertIn("no respondió al ping inicial", logs.output[0])

    def test_deploy_simulation_includes_startup_probe(self):
        shell = shutil.which("pwsh") or shutil.which("powershell")
        if not shell:
            self.skipTest("PowerShell no está disponible para ejecutar la simulación")
        plan = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "deploy/3-deploy-backend.ps1")],
            check=True, capture_output=True, text=True, errors="replace", timeout=15,
        ).stdout
        deploy_commands = [line for line in plan.splitlines() if line.startswith("gcloud run deploy ")]
        self.assertEqual(len(deploy_commands), 1)
        self.assertIn(STARTUP_PROBE, deploy_commands[0])

    def test_dev_workflow_applies_the_same_startup_probe(self):
        workflow = (ROOT / ".github/workflows/deploy-dev.yml").read_text(encoding="utf-8")
        self.assertIn(STARTUP_PROBE, workflow)
