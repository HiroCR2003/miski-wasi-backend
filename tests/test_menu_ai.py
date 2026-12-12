import asyncio
import io
import json
import os
import struct
import unittest
import wave
from copy import deepcopy
from unittest.mock import AsyncMock, patch
from urllib.error import HTTPError
from zlib import compress, crc32

from fastapi import HTTPException, Request
from pydantic import ValidationError

os.environ.setdefault("ADMIN_TOKEN", "unit-test")
os.environ.setdefault("SMTP_USER", "test@example.invalid")
os.environ.setdefault("SMTP_PASS", "unit-test")
os.environ.setdefault("ADMIN_NOTIFY_EMAIL", "test@example.invalid")

from app.schemas.menu_ai import ApplyMenu, ExtractedMenu, MISSING_DRINK
from app.services import menu_ai_apply, menu_ai_providers
from app.services.menu_ai_match import CatalogMatcher, normalize_name
from app.services.menu_ai_media import MAX_IMAGE, MenuMedia, read_menu_media


CATALOG = [
    {"id": "milanesa", "name": "Milanesa", "category": "fondo"},
    {"id": "seco", "name": "Frejoles con Seco de Pollo", "category": "fondo"},
    {"id": "pechuga", "name": "Pechuga de Pollo a la Plancha", "category": "fondo"},
]


class MatchingTests(unittest.TestCase):
    def test_sample_catalog(self):
        matcher = CatalogMatcher(CATALOG, [])
        self.assertEqual(matcher.match("Milanesa", "fondo"), {"status": "existing", "itemId": "milanesa"})
        self.assertEqual(matcher.match("Pollo al Horno", "fondo"), {"status": "new"})
        self.assertEqual(matcher.match("Frejol c/ seco de pollo", "fondo")["itemId"], "seco")
        choice = matcher.match("Frejoles con Seco de Cordero", "fondo")
        self.assertEqual((choice["status"], choice["candidateId"], choice["defaultChoice"]), ("similar", "seco", "new"))
        choice = matcher.match("Pechuga a la plancha", "fondo")
        self.assertEqual((choice["status"], choice["candidateId"], choice["defaultChoice"]), ("similar", "pechuga", "same"))
        short = CatalogMatcher([{"id": "seco", "name": "Seco de Pollo", "category": "fondo"}], [])
        self.assertEqual(short.match("Seco de Cordero", "fondo")["defaultChoice"], "new")

    def test_normalization_and_alias(self):
        self.assertEqual(normalize_name("¡TEQUEÑOS c/ Guacamóle!"), "tequeno con guacamole")
        matcher = CatalogMatcher(CATALOG, [{"aliasNormalized": "pechuga a la plancha", "itemId": "pechuga"}])
        self.assertEqual(matcher.match("Pechuga a la plancha", "fondo"), {"status": "existing", "itemId": "pechuga"})
        stale = CatalogMatcher([], [{"aliasNormalized": "pechuga a la plancha", "itemId": "pechuga"}])
        self.assertEqual(stale.match("Pechuga a la plancha", "fondo"), {"status": "new"})

    def test_spelling_and_different_preparations(self):
        matcher = CatalogMatcher([{"id": "filete", "name": "Filete de Pollo a la Romana", "category": "fondo"}], [])
        self.assertEqual(matcher.match("Filete de Pollo a la Romanna", "fondo")["defaultChoice"], "same")
        self.assertNotEqual(matcher.match("Filete de Pollo a la BBQ", "fondo").get("defaultChoice"), "same")


class SchemaTests(unittest.TestCase):
    def test_flyer(self):
        menu = menu_ai_providers.fake_menu()
        self.assertEqual(len(menu.entradas), 4)
        self.assertEqual(len(menu.fondos), 10)
        self.assertEqual(menu.entradas[0].name, "Sustancia de Carne")
        self.assertEqual(menu.price, 15)
        self.assertEqual(menu.promo.model_dump(), {"price": 13, "note": "Recojo en local antes de las 11:30 a.m."})
        self.assertEqual(menu.warnings, [MISSING_DRINK])

    def test_invalid_results(self):
        sample = menu_ai_providers.fake_menu().model_dump()
        for update in ({"price": "15"}, {"price": float("inf")}, {"price": -1}, {"promo": {"price": 13}},
                       {"entradas": [{"name": "Sopa:", "suggestedDescription": ""}]},
                       {"entradas": [{"name": "Ensalada", "suggestedDescription": "a" * 91}]}):
            with self.subTest(update=update), self.assertRaises(ValidationError):
                ExtractedMenu.model_validate({**sample, **update})
        with self.assertRaises(ValidationError):
            ExtractedMenu.model_validate(dict(entradas=[], fondos=[], bebidas=[], carta=[], price=None, warnings=[]))


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    media = MenuMedia(b"test", "image/png", "png")

    async def test_invalid_openai_falls_back_to_gemini(self):
        with (
            patch.object(menu_ai_providers.settings, "MENU_AI_FAKE", False),
            patch.object(menu_ai_providers.settings, "OPENAI_API_KEY", "key-for-mock"),
            patch.object(menu_ai_providers, "openai_extract", AsyncMock(return_value="{}")) as first,
            patch.object(menu_ai_providers, "gemini_extract", AsyncMock(
                return_value=menu_ai_providers.fake_menu().model_dump_json(),
            )) as second,
        ):
            provider, result = await menu_ai_providers.extract_menu(self.media)
        first.assert_awaited_once_with(self.media)
        second.assert_awaited_once_with(self.media)
        self.assertEqual((provider, result.price), ("gemini", 15))

    async def test_both_providers_fail(self):
        async def hang(_):
            await asyncio.Event().wait()

        with (
            patch.object(menu_ai_providers.settings, "MENU_AI_FAKE", False),
            patch.object(menu_ai_providers.settings, "OPENAI_API_KEY", "key-for-mock"),
            patch.object(menu_ai_providers, "PROVIDER_TIMEOUT", 0.01),
            patch.object(menu_ai_providers, "openai_extract", hang),
            patch.object(menu_ai_providers, "gemini_extract", AsyncMock(side_effect=OSError)),
            self.assertRaisesRegex(menu_ai_providers.ProviderUnavailable, "No pudimos leer el menú"),
        ):
            await menu_ai_providers.extract_menu(self.media)

    async def test_openai_audio_transcribes_before_structuring(self):
        mock_response = {"choices": [{"message": {"content": menu_ai_providers.fake_menu().model_dump_json()}}]}
        with (
            patch.object(menu_ai_providers.settings, "OPENAI_API_KEY", "key-for-mock"),
            patch.object(menu_ai_providers, "_post", side_effect=[
                {"text": "Milanesa, menú a quince soles"}, mock_response,
            ]) as transport,
        ):
            await menu_ai_providers.openai_extract(MenuMedia(b"sample", "audio/webm", "webm"))
        (audio, completion) = [call.args for call in transport.call_args_list]
        self.assertTrue(audio[0].endswith("/audio/transcriptions"))
        self.assertIn(b"menu.webm", audio[1])
        content = json.loads(completion[1])["messages"][-1]["content"]
        self.assertEqual(content[0]["text"], "Milanesa, menú a quince soles")

    async def test_fake_skips_transport(self):
        with patch.object(menu_ai_providers.settings, "MENU_AI_FAKE", True), patch.object(menu_ai_providers, "_post") as transport:
            provider, menu = await menu_ai_providers.extract_menu(self.media)
        transport.assert_not_called()
        self.assertEqual((provider, menu.price), ("fake", 15))

    async def test_missing_keys_report_unconfigured(self):
        with (
            patch.object(menu_ai_providers.settings, "MENU_AI_FAKE", False),
            patch.object(menu_ai_providers.settings, "OPENAI_API_KEY", ""),
            patch.object(menu_ai_providers.settings, "GEMINI_API_KEY", " "),
            patch.object(menu_ai_providers, "_post") as transport,
            self.assertRaises(menu_ai_providers.MenuAIUnconfigured),
        ):
            await menu_ai_providers.extract_menu(self.media)
        transport.assert_not_called()

    async def test_temporarily_unavailable_provider_retries_once(self):
        error = HTTPError("https://example.invalid", 503, "Unavailable", {}, None)
        with (
            patch.object(menu_ai_providers.settings, "MENU_AI_FAKE", False),
            patch.object(menu_ai_providers.settings, "OPENAI_API_KEY", "key-for-mock"),
            patch.object(menu_ai_providers, "openai_extract", AsyncMock(side_effect=menu_ai_providers.ProviderUnavailable)),
            patch.object(menu_ai_providers, "gemini_extract", AsyncMock(side_effect=[
                error, menu_ai_providers.fake_menu().model_dump_json(),
            ])) as gemini,
            patch.object(menu_ai_providers.asyncio, "sleep", AsyncMock()),
        ):
            provider, _ = await menu_ai_providers.extract_menu(self.media)
        self.assertEqual(provider, "gemini")
        self.assertEqual(gemini.await_count, 2)

    async def test_provider_errors_distinguish_balance_and_outage(self):
        balance = HTTPError("https://example.invalid", 429, "Limit", {}, io.BytesIO(
            b'{"error":{"code":"credit_balance_exhausted"}}',
        ))
        outage = HTTPError("https://example.invalid", 503, "Unavailable", {}, None)
        with (
            patch.object(menu_ai_providers.settings, "MENU_AI_FAKE", False),
            patch.object(menu_ai_providers.settings, "OPENAI_API_KEY", "key-for-mock"),
            patch.object(menu_ai_providers, "openai_extract", AsyncMock(side_effect=balance)),
            patch.object(menu_ai_providers, "gemini_extract", AsyncMock(side_effect=outage)),
            patch.object(menu_ai_providers.asyncio, "sleep", AsyncMock()),
            self.assertRaisesRegex(menu_ai_providers.ProviderUnavailable, "agotó su saldo.*Gemini está temporalmente"),
        ):
            await menu_ai_providers.extract_menu(self.media)


class CollectionDouble:
    def __init__(self, initial=()):
        self.documents = deepcopy(list(initial))

    def find(self, *_, **__):
        return self

    async def to_list(self, length):
        return deepcopy(self.documents)

    async def find_one(self, query, **_):
        return next((doc for doc in self.documents if all(doc.get(key) == value for key, value in query.items())), None)

    async def update_one(self, query, update, **_):
        document = await self.find_one(query)
        if document is None:
            document = {**query, **update.get("$setOnInsert", {})}
            self.documents.append(document)
        document.update(update.get("$set", {}))
        return document

    async def find_one_and_update(self, query, update, **kwargs):
        result = await self.update_one(query, update, **kwargs)
        return {key: value for key, value in result.items() if key != "_id"}


class ApplyTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def review(**overrides):
        return ApplyMenu.model_validate({
            "date": "2026-12-10", "menuName": "Menú del Día", "price": 15,
            "entradas": [], "bebidas": [], "carta": [],
            "fondos": [
                {"itemId": "milanesa"}, {"itemId": "pechuga"},
                {"new": {"name": "Pollo al Horno", "category": "fondo", "description": "Pollo al horno."}},
                {"new": {"name": "pollo AL HÓRNO", "category": "fondo"}},
            ],
            "aliases": [{"alias": "Pechuga a la Plancha", "itemId": "pechuga"}],
            "promoNote": "S/ 13 · Recojo en local antes de las 11:30 a.m.",
            **overrides,
        })

    async def test_repeat_is_idempotent_and_keeps_existing_fields(self):
        items, aliases = CollectionDouble(CATALOG), CollectionDouble()
        menus = CollectionDouble([{
            "_id": "mongo-id", "id": "legacy", "date": "2026-12-10", "isActive": True,
            "extras": ["aji"], "deliveryFee": 7, "stats": {"numOrders": 8},
        }])
        with (
            patch.multiple(menu_ai_apply, col_items=lambda: items, col_menus=lambda: menus,
                           col_menu_item_aliases=lambda: aliases),
            patch.multiple("app.routers.admin_catalog", col_items=lambda: items, col_menus=lambda: menus),
        ):
            first = await menu_ai_apply._apply_review(self.review())
            second = await menu_ai_apply._apply_review(self.review())
            active = await menu_ai_apply._apply_review(self.review(activate=True))
        self.assertEqual(first["courses"], second["courses"])
        self.assertEqual(len(first["courses"]["fondo"]), 3)
        self.assertEqual(len(items.documents), 4)
        self.assertEqual(items.documents[-1]["imageUrl"], "")
        self.assertEqual(items.documents[-1]["stats"], {"numRequests": 0})
        self.assertEqual(len(menus.documents), 1)
        self.assertEqual((second["id"], second["extras"], second["deliveryFee"]), ("legacy", ["aji"], 7))
        self.assertEqual(second["stats"], {"numOrders": 8})
        self.assertEqual((second["price"], second["promoNote"]), (15, self.review().promoNote))
        self.assertFalse(second["isActive"])
        self.assertTrue(active["isActive"])
        self.assertEqual(len(aliases.documents), 1)
        self.assertEqual(aliases.documents[0]["aliasNormalized"], "pechuga a la plancha")

    async def test_invalid_reference_fails_before_catalog_writes(self):
        broken = self.review(bebidas=[{"itemId": "borrado"}])
        with (
            patch.object(menu_ai_apply, "col_items", return_value=CollectionDouble(CATALOG)),
            patch.object(menu_ai_apply, "save_catalog_item", AsyncMock()) as insert,
            self.assertRaises(HTTPException),
        ):
            await menu_ai_apply._apply_review(broken)
        insert.assert_not_awaited()

    async def test_import_keeps_the_configured_refresco_without_adding_unselected_drinks(self):
        drink = {"id": "cedron", "name": "Cedrón", "category": "bebida", "menuType": "menu_diario"}
        items, menus, aliases = CollectionDouble([*CATALOG, drink]), CollectionDouble(), CollectionDouble()
        with (
            patch.multiple(menu_ai_apply, col_items=lambda: items, col_menus=lambda: menus,
                           col_menu_item_aliases=lambda: aliases),
            patch.multiple("app.routers.admin_catalog", col_items=lambda: items, col_menus=lambda: menus),
        ):
            first = await menu_ai_apply._apply_review(self.review(menuId="menu_ai", defaultDrinkId="cedron"))
            second = await menu_ai_apply._apply_review(self.review(menuId="menu_ai"))
            cleared = await menu_ai_apply._apply_review(self.review(menuId="menu_ai", defaultDrinkId=None))
        for menu in (first, second):
            self.assertEqual(menu["defaultDrinkId"], "cedron")
            self.assertEqual(menu["courses"]["bebida"], ["cedron"])
        self.assertIsNone(cleared["defaultDrinkId"])
        self.assertEqual(cleared["courses"]["bebida"], [])


def upload_request(data, extra_part=b"", declared_type=b"image/jpeg"):
    boundary = b"menu-test-upload"
    part = (
        b"--" + boundary + b'\r\nContent-Disposition: form-data; name="file"; filename="flyer.jpg"\r\n'
        b"Content-Type: " + declared_type + b"\r\n\r\n"
    )
    body = part + data + b"\r\n" + extra_part + b"--" + boundary + b"--\r\n"
    chunks = iter([body[:53], body[53:]])

    async def receive():
        chunk = next(chunks, None)
        return {"type": "http.request", "body": chunk or b"", "more_body": chunk is not None}

    return Request({"type": "http", "headers": [(b"content-type", b"multipart/form-data; boundary=" + boundary)]}, receive)


def png_sample(padding=0):
    def chunk(kind, data=b""):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc32(kind + data))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
        + (chunk(b"tEXt", b"fixture\x00" + b"a" * padding) if padding else b"")
        + chunk(b"IDAT", compress(b"\x00\xff"))
        + chunk(b"IEND")
    )


def fragmented_m4a_sample(milliseconds):
    def box(kind, data):
        return struct.pack(">I", 8 + len(data)) + kind + data

    def words(*values):
        return struct.pack(f">{len(values)}I", *values)

    header = box(b"mdhd", words(0, 0, 0, 1000, 0))
    handler = box(b"hdlr", words(0, 0) + b"soun")
    track = box(b"tkhd", words(0, 0, 0, 1)) + box(b"mdia", header + handler)
    fragment = box(b"tfhd", words(8, 1, 20)) + box(b"tfdt", words(0, milliseconds - 20)) + box(b"trun", words(0, 1))
    return (
        box(b"ftyp", b"M4A " + words(0)) + box(b"moov", box(b"trak", track))
        + box(b"moof", box(b"traf", fragment)) + box(b"mdat", b"test")
    )


class MediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_actual_type_and_limits(self):
        image = png_sample()
        parsed = await read_menu_media(upload_request(image, declared_type=b"application/octet-stream"))
        self.assertEqual((parsed.mime, parsed.data), ("image/png", image))
        for data, code in ((b"not-an-image", 400), (b"\xff\xd8\xfftest\xff\xd9", 400), (png_sample(MAX_IMAGE), 413)):
            with self.subTest(code=code), self.assertRaises(HTTPException) as raised:
                await read_menu_media(upload_request(data))
            self.assertEqual(raised.exception.status_code, code)

    async def test_rejects_two_files_and_long_audio(self):
        extra = b'--menu-test-upload\r\nContent-Disposition: form-data; name="other"\r\n\r\n2\r\n'
        with self.assertRaises(HTTPException) as raised:
            await read_menu_media(upload_request(b"test", extra_part=extra))
        self.assertEqual(raised.exception.status_code, 400)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setparams((1, 1, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(bytes(8000 * 190))
        with self.assertRaises(HTTPException) as raised:
            await read_menu_media(upload_request(buffer.getvalue()))
        self.assertEqual(raised.exception.status_code, 413)

    async def test_reads_duration_from_fragmented_m4a(self):
        accepted = await read_menu_media(upload_request(fragmented_m4a_sample(2500)))
        self.assertEqual((accepted.mime, accepted.extension), ("audio/mp4", "m4a"))
        with self.assertRaises(HTTPException) as raised:
            await read_menu_media(upload_request(fragmented_m4a_sample(185000)))
        self.assertEqual(raised.exception.status_code, 413)
