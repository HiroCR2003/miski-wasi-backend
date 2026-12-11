import base64
import io
import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.error import HTTPError

from bson import ObjectId
from fastapi import HTTPException, Request

os.environ.setdefault("ADMIN_TOKEN", "unit-test")
os.environ.setdefault("SMTP_USER", "test@example.invalid")
os.environ.setdefault("SMTP_PASS", "unit-test")
os.environ.setdefault("ADMIN_NOTIFY_EMAIL", "test@example.invalid")

from app.routers import admin_catalog, dish_images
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
    async def test_generation_uses_serving_answers_and_only_attached_references(self):
        providers = dish_image_providers
        with (
            patch.object(providers.settings, "MENU_AI_FAKE", False),
            patch.object(dish_images, "_take_generation_slot", AsyncMock()),
            patch.object(providers, "openai_generate", AsyncMock(return_value=[PNG_BASE64])) as generate,
            patch.object(dish_images, "store_image", AsyncMock(return_value={"imageUrl": "/api/images/demo"})),
        ):
            result = await dish_images.generate(multipart(
                ("dishName", b"Pollo al horno", None),
                ("description", b"Pollo con papas", None),
                ("servingDetails", b"Papas sancochadas. Acompanamientos: arroz y ensalada.", None),
                ("references[]", PNG, "referencia.png"),
            ), {"_id": "unit-test", "staffId": "admin"})
        prompt, references, count = generate.await_args.args
        self.assertIn("Papas sancochadas", prompt)
        self.assertIn("emplatado confirmado", prompt.lower())
        self.assertIn("No copies sus ingredientes", prompt)
        self.assertEqual((references, count), ([validate_image(PNG)], 1))
        self.assertEqual(result, [{"imageUrl": "/api/images/demo"}])

    async def test_generation_with_description_uses_no_reference_upload(self):
        providers = dish_image_providers
        with (
            patch.object(providers.settings, "MENU_AI_FAKE", False),
            patch.object(providers.settings, "OPENAI_API_KEY", "mock-openai"),
            patch.object(providers, "_generation_post", AsyncMock(return_value={"data": [{"b64_json": PNG_BASE64}]})) as post,
        ):
            await providers.generate_images("Lomo saltado", "", [], 1, description="Con papas doradas.")
        self.assertTrue(post.await_args.args[0].endswith("/images/generations"))
        self.assertIn("Con papas doradas.", post.await_args.args[2]["prompt"])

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

    async def test_generation_reports_credit_and_quota_failures_to_the_panel(self):
        failures = [
            HTTPError("https://example.invalid", 429, "Too Many Requests", {}, io.BytesIO(json.dumps(
                {"error": {"code": "credit_balance_exhausted", "message": "Billing account project-internal"}},
            ).encode())),
            HTTPError("https://example.invalid", 429, "Too Many Requests", {}, io.BytesIO(json.dumps(
                {"error": {"code": 429, "message": "You exceeded your current quota."}},
            ).encode())),
        ]
        providers = dish_image_providers
        with (
            patch.object(providers.settings, "MENU_AI_FAKE", False),
            patch.object(providers.settings, "OPENAI_API_KEY", "mock-openai"),
            patch.object(providers.settings, "GEMINI_API_KEY", "mock-gemini"),
            patch.object(providers, "_generation_post", AsyncMock(side_effect=failures)),
            patch.object(dish_images, "_take_generation_slot", AsyncMock()),
            self.assertRaises(HTTPException) as error,
        ):
            await dish_images.generate(
                multipart(("dishName", b"Pollo al horno", None)), {"_id": "unit-test", "staffId": "admin"},
            )
        self.assertEqual(error.exception.status_code, 502)
        self.assertIn("OpenAI no tiene saldo", error.exception.detail)
        self.assertIn("Gemini no tiene cuota", error.exception.detail)
        self.assertNotIn("project-internal", error.exception.detail)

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
    async def test_firebase_upload_keeps_public_url_and_registers_only_metadata_in_gridfs(self):
        bucket = Mock(upload_from_stream_with_id=AsyncMock())
        files = Mock(update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)))
        blob = Mock()
        client = Mock()
        client.bucket.return_value.blob.return_value = blob
        with (
            patch.object(dish_image_store.settings, "FIREBASE_STORAGE_BUCKET", "gs://test-bucket"),
            patch.object(dish_image_store, "_firebase_client", return_value=client),
            patch.object(dish_image_store, "image_bucket", return_value=bucket),
            patch.object(dish_image_store, "image_files", return_value=files),
        ):
            result = await dish_image_store.store_image(validate_image(PNG), "admin", "upload")
        identifier, filename, data = bucket.upload_from_stream_with_id.await_args.args
        metadata = bucket.upload_from_stream_with_id.await_args.kwargs["metadata"]
        self.assertEqual((filename, data, metadata["status"]), ("plato.png", b"", "uploading"))
        self.assertEqual(result["imageUrl"], f"/api/images/{identifier}")
        client.bucket.assert_called_once_with("test-bucket")
        client.bucket.return_value.blob.assert_called_once_with(f"dish-images/{identifier}.png")
        blob.upload_from_string.assert_called_once_with(
            PNG, content_type="image/png", if_generation_match=0, timeout=(5, 15), retry=None,
        )
        self.assertEqual(files.update_one.await_args.args[1], {"$set": {"metadata.status": "temp"}})

    async def test_gridfs_upload_remains_available_with_firebase_disabled(self):
        identifier = ObjectId()
        bucket = Mock(upload_from_stream=AsyncMock(return_value=identifier))
        with (
            patch.object(dish_image_store.settings, "FIREBASE_STORAGE_BUCKET", ""),
            patch.object(dish_image_store, "image_bucket", return_value=bucket),
        ):
            result = await dish_image_store.store_image(validate_image(PNG), "admin", "generated", provider="fake")
        self.assertEqual(result["imageUrl"], f"/api/images/{identifier}")
        self.assertEqual(result["provider"], "fake")
        self.assertEqual(bucket.upload_from_stream.await_args.args, ("plato.png", PNG))

    async def test_firebase_public_image_and_etag(self):
        identifier = str(ObjectId())
        metadata = {"contentType": "image/png", "firebaseBucket": "test-bucket", "status": "used"}
        bucket = Mock(open_download_stream=AsyncMock(return_value=SimpleNamespace(metadata=metadata, length=0)))
        with (
            patch.object(dish_images, "image_bucket", return_value=bucket),
            patch.object(dish_images, "download_firebase_image", AsyncMock(return_value=PNG)) as download,
        ):
            response = await dish_images.image(identifier, Request({"type": "http", "headers": []}))
            cached = await dish_images.image(identifier, Request({
                "type": "http", "headers": [(b"if-none-match", response.headers["etag"].encode())],
            }))
        self.assertEqual(response.body, PNG)
        self.assertEqual(response.headers["content-length"], str(len(PNG)))
        self.assertEqual(cached.status_code, 304)
        download.assert_awaited_once_with(metadata)

    async def test_firebase_image_is_unavailable_until_upload_finishes(self):
        metadata = {"firebaseBucket": "test-bucket", "status": "uploading"}
        bucket = Mock(open_download_stream=AsyncMock(return_value=SimpleNamespace(metadata=metadata)))
        with patch.object(dish_images, "image_bucket", return_value=bucket), self.assertRaises(HTTPException) as error:
            await dish_images.image(str(ObjectId()), Request({"type": "http", "headers": []}))
        self.assertEqual(error.exception.status_code, 404)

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
                if status in query["metadata.status"]["$in"] and created < cutoff:
                    yield {"_id": identifier}

        async def claim(query, _update):
            self.assertEqual(query["metadata.status"], {"$in": ["temp", "uploading"]})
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
