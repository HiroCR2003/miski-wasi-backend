import asyncio
import json
import unittest
from datetime import date, datetime
from unittest.mock import AsyncMock, Mock, patch

from pymongo import ReturnDocument

from app.core import admin_auth
from app.core.config import PRIVACY_POLICY_VERSION, settings
from app.main import app
from app.routers import complaints
from app.services import complaint_service, order_service
from app.services.menu_rates import LIMA


async def request(method, path, body=None, *, token=None, query="", forwarded_for=None):
    messages = []
    headers = [(b"content-type", b"application/json")]
    if token:
        headers.append((b"x-admin-token", token.encode()))
    if forwarded_for is not None:
        headers.append((b"x-forwarded-for", forwarded_for.encode()))
    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "query_string": query.encode(),
        "headers": headers,
        "scheme": "http",
        "client": ("192.0.2.5", 54321),
    }

    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode()}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    return messages[0]["status"], json.loads(messages[-1]["body"])


COMPLAINT = {
    "firstName": "Ana", "lastName": "Pérez", "address": "Calle de prueba 123",
    "documentType": "DNI", "documentNumber": "01234567", "email": "ana@example.com",
    "phone": "+51 987 654 321", "goodType": "producto", "goodDescription": "Menú",
    "claimedAmount": "15.00", "orderNumber": "ORD-TEST", "kind": "reclamo",
    "details": "El pedido llegó incompleto. <b>Test</b>", "consumerRequest": "Reposición",
    "privacyAccepted": True,
}
NOW = datetime(2026, 12, 4, 20, 30, tzinfo=LIMA)


class ComplaintsTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.records = Mock(insert_one=AsyncMock(), find_one=AsyncMock(), update_one=AsyncMock())
        self.sequence = {}

        async def increment(key, update, **_):
            year = key["_id"]
            self.sequence[year] = self.sequence.get(year, 0) + update["$inc"]["sequence"]
            return {"sequence": self.sequence[year]}

        self.counters = Mock(find_one_and_update=AsyncMock(side_effect=increment))
        self.mail = Mock(return_value=True)
        self.enterContext(patch.object(complaints, "submission_counts", {}))
        self.enterContext(patch.object(complaints, "reset_at", 0))
        self.enterContext(patch.object(complaint_service, "get_db", return_value={
            "complaints": self.records, "complaint_counters": self.counters,
        }))
        self.clock = self.enterContext(patch.object(complaint_service, "lima_now", return_value=NOW))
        self.enterContext(patch.object(complaint_service.email_service, "send_email_sync", self.mail))

    async def test_creates_atomic_number_in_lima_and_sends_the_complete_receipt(self):
        self.enterContext(patch.object(settings, "LEGAL_BUSINESS_NAME", "Restaurante Prueba SAC"))
        self.enterContext(patch.object(settings, "COMPLAINTS_NOTIFY_EMAIL", ""))
        first, second = await asyncio.gather(*(request("POST", "/api/complaints", COMPLAINT) for _ in range(2)))
        self.assertEqual({first[0], second[0]}, {201})
        self.assertEqual({first[1]["number"], second[1]["number"]}, {"LR-2026-000001", "LR-2026-000002"})
        self.assertEqual(first[1]["createdAt"], "2026-12-04T20:30:00-05:00")
        self.assertEqual(first[1]["dueDate"], "2026-12-25")
        self.assertEqual(complaint_service.add_business_days(date(2026, 12, 5), 15), date(2026, 12, 25))
        self.assertTrue(first[1]["emailSent"])
        self.counters.find_one_and_update.assert_awaited_with(
            {"_id": "2026"}, {"$inc": {"sequence": 1}}, upsert=True, return_document=ReturnDocument.AFTER,
        )
        record = self.records.insert_one.await_args_list[0].args[0]
        self.assertEqual(record["status"], "pendiente")
        self.assertEqual(record["number"], record["_id"])
        self.assertNotIn("website", record)
        customers = [call.args for call in self.mail.call_args_list if call.args[0] == COMPLAINT["email"]]
        self.assertEqual(len(customers), 2)
        for value in ("Restaurante Prueba SAC", "Ana Pérez", "01234567", "ORD-TEST", "Reposición", "&lt;b&gt;Test&lt;/b&gt;"):
            self.assertIn(value, customers[0][2])
        restaurant = [call for call in self.mail.call_args_list if call.args[0] == settings.ADMIN_NOTIFY_EMAIL]
        self.assertEqual(len(restaurant), 2)
        self.clock.return_value = datetime(2027, 1, 1, tzinfo=LIMA)
        self.assertEqual((await request("POST", "/api/complaints", COMPLAINT))[1]["number"], "LR-2027-000001")

    async def test_validates_document_guardian_privacy_and_email(self):
        for changes in (
            {"documentNumber": "1234"},
            {"documentType": "CE", "documentNumber": "ABC123456"},
            {"documentType": "pasaporte", "documentNumber": "A?#123"},
            {"isMinor": True},
            {"isMinor": True, "guardianName": "  "},
            {"email": "ana@example"},
            {"privacyAccepted": False},
        ):
            with self.subTest(changes=changes):
                status, _ = await request("POST", "/api/complaints", {**COMPLAINT, **changes})
                self.assertEqual(status, 422)
        self.records.insert_one.assert_not_awaited()

        for changes, expected_number in [
            ({"isMinor": True, "guardianName": "María Pérez"}, "01234567"),
            ({"documentType": "CE", "documentNumber": "001234567"}, "001234567"),
            ({"documentType": "pasaporte", "documentNumber": "aa-123"}, "AA-123"),
        ]:
            self.assertEqual((await request("POST", "/api/complaints", {**COMPLAINT, **changes}))[0], 201)
            self.assertEqual(self.records.insert_one.await_args.args[0]["documentNumber"], expected_number)

    async def test_mail_failure_does_not_undo_the_complaint_or_prevent_restaurant_notice(self):
        def send(recipient, _subject, _body):
            if recipient == COMPLAINT["email"]:
                raise OSError("SMTP failed")
            return True

        self.mail.side_effect = send
        self.enterContext(patch.object(settings, "COMPLAINTS_NOTIFY_EMAIL", "libro@example.com"))
        with self.assertLogs(complaint_service.logger, level="ERROR") as log:
            status, body = await request("POST", "/api/complaints", COMPLAINT)
        self.assertEqual(status, 201)
        self.assertFalse(body["emailSent"])
        self.records.insert_one.assert_awaited_once()
        self.assertEqual({call.args[0] for call in self.mail.call_args_list}, {COMPLAINT["email"], "libro@example.com"})
        self.assertIn(body["number"], log.output[0])

    async def test_honeypot_and_rate_limit(self):
        self.assertEqual((await request("POST", "/api/complaints", {**COMPLAINT, "website": "spam"}))[0], 422)
        self.records.insert_one.assert_not_awaited()
        with patch.object(complaints, "RATE_LIMIT", 2):
            self.assertEqual((await request("POST", "/api/complaints", COMPLAINT))[0], 201)
            self.assertEqual((await request("POST", "/api/complaints", COMPLAINT))[0], 429)

    async def test_rate_limit_uses_last_forwarded_ip_and_falls_back_to_peer(self):
        path = "/api/complaints"
        cases = [
            ("198.51.100.20, 203.0.113.10", 201),
            ("198.51.100.99, 203.0.113.10", 429),
            ("198.51.100.20, 203.0.113.11", 201),
            (None, 201),
            ("203.0.113.12, invalid", 429),
        ]
        with patch.object(complaints, "RATE_LIMIT", 1):
            for forwarded_for, expected in cases:
                with self.subTest(forwarded_for=forwarded_for):
                    status, _ = await request("POST", path, COMPLAINT, forwarded_for=forwarded_for)
                    self.assertEqual(status, expected)

    async def test_admin_routes_require_admin_role(self):
        paths = [
            ("GET", "/api/admin/complaints", None),
            ("GET", "/api/admin/complaints/LR-2026-000001", None),
            ("PATCH", "/api/admin/complaints/LR-2026-000001/response", {"responseText": "Repondremos el pedido."}),
        ]
        for method, path, payload in paths:
            with self.subTest(path=path):
                self.assertEqual((await request(method, path, payload))[0], 401)
        with patch.object(admin_auth, "get_session", AsyncMock(return_value={"role": "mozo"})):
            for method, path, payload in paths:
                self.assertEqual((await request(method, path, payload, token="test"))[0], 403)
        self.records.find_one.assert_not_awaited()

    async def test_admin_filters_reads_and_registers_a_response_once(self):
        public_response = await request("POST", "/api/complaints", COMPLAINT)
        number = public_response[1]["number"]
        record = self.records.insert_one.await_args.args[0]
        summary = {key: record[key] for key in ("number", "status", "dueDate", "createdAt", "kind")}
        cursor = Mock()
        cursor.sort.return_value = cursor.skip.return_value = cursor.limit.return_value = cursor
        cursor.to_list = AsyncMock(return_value=[summary])
        self.records.find = Mock(return_value=cursor)
        self.records.find_one.return_value = {key: value for key, value in record.items() if key != "_id"}

        async def respond(query, update, **_):
            if query["status"] == record["status"]:
                record.update(update["$set"])
                return {key: value for key, value in record.items() if key != "_id"}
            return None

        self.records.find_one_and_update = AsyncMock(side_effect=respond)
        with patch.object(admin_auth, "get_session", AsyncMock(return_value={"role": "admin"})):
            status, listing = await request("GET", "/api/admin/complaints", token="test", query="status=pendiente")
            self.assertEqual((status, listing), (200, {"items": [summary], "hasMore": False}))
            self.assertEqual(self.records.find.call_args.args[0], {"status": "pendiente"})
            status, detail = await request("GET", f"/api/admin/complaints/{number}", token="test")
            self.assertEqual(status, 200)
            self.assertEqual(detail["consumerRequest"], COMPLAINT["consumerRequest"])
            response_path = f"/api/admin/complaints/{number}/response"
            self.mail.reset_mock()
            status, detail = await request("PATCH", response_path, {"responseText": "Reponemos el pedido."}, token="test")
            self.assertEqual(status, 200)
            self.assertEqual(detail["status"], "respondido")
            self.assertEqual(detail["respondedAt"], NOW.isoformat())
            self.assertTrue(detail["responseEmailSent"])
            self.assertEqual((await request("PATCH", response_path, {"responseText": "Otro texto"}, token="test"))[0], 409)
            self.mail.assert_called_once()
            self.assertEqual(self.mail.call_args.args[0], COMPLAINT["email"])
            self.assertIn("Reponemos el pedido.", self.mail.call_args.args[2])


class OrderConsentTest(unittest.IsolatedAsyncioTestCase):
    async def test_web_order_requires_explicit_consent(self):
        order = {"customer": {"firstName": "Ana", "lastName": "Pérez", "email": "ana@example.com", "phone": "999999999"}}
        with patch.object(order_service.OrderService, "create_order", AsyncMock()) as create:
            for consent in ({}, {"consentAccepted": False}, {"consentAccepted": "true"}):
                status, errors = await request("POST", "/api/orders", {**order, **consent})
                self.assertEqual(status, 422)
                self.assertEqual(errors["detail"][0]["loc"], ["body", "consentAccepted"])
            create.assert_not_awaited()

    async def test_web_order_records_consent_date_and_policy_version_from_server(self):
        order = {
            "customer": {"firstName": "Ana", "lastName": "Pérez", "email": "ana@example.com", "phone": "999999999"},
            "checkout": {"deliveryMethod": "pickup"},
            "consentAccepted": True,
            "consentAcceptedAt": "2020-01-01",
            "privacyPolicyVersion": "untrusted",
        }
        catalog = Mock(get_menus=AsyncMock(return_value=[]), get_items=AsyncMock(return_value=[]),
                       get_extras=AsyncMock(return_value=[]))
        orders = Mock(insert_one=AsyncMock())
        with (
            patch.object(order_service, "catalog_svc", catalog),
            patch.object(order_service, "col_orders", return_value=orders),
            patch.object(order_service, "price_order", side_effect=lambda payload, *_args, **_kwargs: payload),
            patch.object(order_service, "time", Mock(time=Mock(return_value=NOW.timestamp()))),
            patch.object(order_service.email_svc, "send_order_confirmation", AsyncMock()),
            patch.object(order_service.manager, "broadcast_new_order", AsyncMock()),
        ):
            self.assertEqual((await request("POST", "/api/orders", order))[0], 200)
        doc = orders.insert_one.await_args.args[0]
        self.assertTrue(doc["payload"]["consentAccepted"])
        self.assertEqual(doc["consentAcceptedAt"], NOW.isoformat())
        self.assertEqual(doc["privacyPolicyVersion"], PRIVACY_POLICY_VERSION)
