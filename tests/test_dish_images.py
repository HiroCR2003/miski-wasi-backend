import base64
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bson import ObjectId
from fastapi import HTTPException, Request

os.environ.setdefault("ADMIN_TOKEN", "unit-test")
os.environ.setdefault("SMTP_USER", "test@example.invalid")
os.environ.setdefault("SMTP_PASS", "unit-test")
os.environ.setdefault("ADMIN_NOTIFY_EMAIL", "test@example.invalid")

from app.routers import admin_catalog
from app.services import dish_image_providers, dish_image_store
from app.services.dish_image_fake import demo_png, demo_key
from app.services.dish_image_media import UPLOAD_LIMIT, image_form, validate_image

PNG = demo_png(demo_key("lomo saltado"))
PNG_BASE64 = base64.b64encode(PNG).decode()


def multipart(*parts):
    body = b""
    for name, content, filename in parts:
        body += f'--test-boundary\r\nContent-Disposition: form-data; name="{name}"'.encode()
        if filename:
            body += f'; filename="{filename}"\r\nContent-Type: image/png'.encode()
        body += b"\r\n\r\n" + content + b"\r\n"
    body += b"--test-boundary--\r\n"
    return Request(
        {"type": "http", "headers": [(b"content-type", b"multipart/form-data; boundary=test-boundary")]},
        AsyncMock(return_value={"type": "http.request", "body": body}),
    )


class ImageMediaTests(unittest.IsolatedAsyncioTestCase):
    async def test_multipart_fields_and_repeated_references(self):
        fields, files = await image_form(multipart(
            ("dishName", "Ají de Gallina".encode(), None),
            ("references[]", PNG, "a.png"), ("references[]", PNG, "b.png"),
        ), 3)
        self.assertEqual(fields, {"dishName": "Ají de Gallina"})
        self.assertEqual([name for name, _ in files], ["references[]", "references[]"])
        self.assertTrue(all(media.mime == "image/png" for _, media in files))

    async def test_rejects_oversized_upload_and_reference_count(self):
        for request, maximum, status in (
            (multipart(("file", b"x" * (UPLOAD_LIMIT + 1), "a.png")), 1, 413),
            (multipart(*(("references[]", PNG, "a.png"),) * 4), 3, 400),
        ):
            with self.assertRaises(HTTPException) as error:
                await image_form(request, maximum)
            self.assertEqual(error.exception.status_code, status)

    def test_rejects_invalid_image_formats(self):
        for contents in (b"<svg/>", PNG[:-8]):
            with self.assertRaises(HTTPException) as error:
                validate_image(contents)
            self.assertEqual(error.exception.status_code, 415)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_generation_openai_edits_then_gemini_includes_references(self):
        providers = dish_image_providers
        response = {"candidates": [{"content": {"parts": [{"inlineData": {"data": PNG_BASE64}}]}}]}
        with (
            patch.object(providers.settings, "MENU_AI_FAKE", False),
            patch.object(providers.settings, "OPENAI_API_KEY", "mock-openai"),
            patch.object(providers.settings, "GEMINI_API_KEY", "mock-gemini"),
            patch.object(providers, "_generation_post", AsyncMock(side_effect=[OSError(), response, response])) as post,
        ):
            name, photos = await providers.generate_images("Lomo saltado", "Vajilla de barro", [validate_image(PNG)], 2)
        self.assertEqual(name, "gemini")
        self.assertEqual([photo.data for photo in photos], [PNG, PNG])
        edit, *gemini = post.await_args_list
        self.assertTrue(edit.args[0].endswith("/images/edits"))
        self.assertIn(b'name="image[]"', edit.args[2])
        self.assertIn(PNG, edit.args[2])
        for call in gemini:
            text, reference = call.args[2]["contents"][0]["parts"]
            self.assertIn("Vajilla de barro", text["text"])
            self.assertEqual(reference["inlineData"], {"mimeType": "image/png", "data": PNG_BASE64})

    async def test_fake_generates_images_locally(self):
        providers = dish_image_providers
        with (
            patch.object(providers.settings, "MENU_AI_FAKE", True),
            patch.object(providers, "_read_json") as transport,
        ):
            provider, photos = await providers.generate_images("Tamal", "", [], 1)
        self.assertEqual((provider, len(photos)), ("fake", 1))
        self.assertEqual(photos[0].mime, "image/png")
        transport.assert_not_called()


class ImageLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_marks_image_used_before_saving(self):
        identifier = ObjectId()
        files = Mock(update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)))
        items = Mock(update_one=AsyncMock())
        with patch.object(dish_image_store, "image_files", return_value=files), patch.object(
            admin_catalog, "col_items", return_value=items,
        ):
            await admin_catalog.save_catalog_item(admin_catalog.UpsertItemIn(
                id="dish", name="Lomo", price=10, category="carta", menuType="carta",
                imageUrl=f"/api/images/{identifier}",
            ))
        self.assertEqual(files.update_one.await_args.args[0]["_id"], identifier)
        self.assertEqual(files.update_one.await_args.args[1], {"$set": {"metadata.status": "used"}})
        items.update_one.assert_awaited_once()

    async def test_cleanup_keeps_used_recent_and_concurrently_attached_images(self):
        now = datetime.now(timezone.utc)
        old_temp, old_used, recent_temp, concurrently_used = (ObjectId() for _ in range(4))
        files_by_id = {
            old_temp: ("temp", now - timedelta(hours=25)),
            old_used: ("used", now - timedelta(hours=30)),
            recent_temp: ("temp", now - timedelta(hours=2)),
            concurrently_used: ("temp", now - timedelta(hours=30)),
        }

        async def find(query, projection):
            cutoff = query["metadata.createdAt"]["$lt"]
            for identifier, (status, created) in files_by_id.items():
                if status == query["metadata.status"] and created < cutoff:
                    yield {"_id": identifier}

        async def claim(query, _update):
            self.assertEqual(query["metadata.status"], "temp")
            return SimpleNamespace(matched_count=int(query["_id"] != concurrently_used))

        files = Mock(find=find, update_one=AsyncMock(side_effect=claim), delete_one=AsyncMock())
        chunks = Mock(delete_many=AsyncMock())
        with patch.object(dish_image_store, "get_db", return_value={
            "dish_images.files": files, "dish_images.chunks": chunks,
        }):
            await dish_image_store.clean_temp_images(now)
        chunks.delete_many.assert_awaited_once_with({"files_id": old_temp})
        self.assertEqual(files.delete_one.await_args.args[0]["_id"], old_temp)
        self.assertEqual(files.update_one.await_count, 2)
