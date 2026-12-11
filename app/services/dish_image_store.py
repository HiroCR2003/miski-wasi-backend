import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from functools import cache

from bson import ObjectId
from fastapi import HTTPException
from google.api_core.exceptions import GoogleAPIError, NotFound
from google.auth.exceptions import GoogleAuthError
from google.cloud import storage
from motor.motor_asyncio import AsyncIOMotorGridFSBucket
from pymongo.errors import PyMongoError
from requests.exceptions import RequestException

from app.core.config import settings
from app.db.mongo import get_db

BUCKET = "dish_images"
IMAGE_PATH = "/api/images/"
IMAGE_ID = re.compile(r"[0-9a-fA-F]{24}")
NOT_FOUND = "La foto ya no está disponible."
STORAGE_UNAVAILABLE = "No pudimos acceder al almacenamiento de fotos. Intenta de nuevo más tarde."
logger = logging.getLogger(__name__)


def image_bucket():
    return AsyncIOMotorGridFSBucket(get_db(), bucket_name=BUCKET)


def image_files():
    return get_db()[f"{BUCKET}.files"]


@cache
def _firebase_client(credentials_file):
    if credentials_file:
        return storage.Client.from_service_account_json(credentials_file)
    return storage.Client()


async def _firebase_request(metadata, operation, *, missing_ok=False):
    def request():
        client = _firebase_client(settings.FIREBASE_STORAGE_CREDENTIALS_FILE)
        blob = client.bucket(metadata["firebaseBucket"]).blob(metadata["firebaseObject"])
        return operation(blob)

    try:
        return await asyncio.to_thread(request)
    except (GoogleAPIError, GoogleAuthError, RequestException, OSError, ValueError) as error:
        if missing_ok and isinstance(error, NotFound):
            return None
        logger.warning("Fotos de Firebase: operación fallida (%s)", type(error).__name__)
        raise HTTPException(503, STORAGE_UNAVAILABLE) from None


async def download_firebase_image(metadata):
    result = await _firebase_request(
        metadata, lambda blob: blob.download_as_bytes(timeout=(5, 15), retry=None), missing_ok=True,
    )
    if result is None:
        raise HTTPException(404, NOT_FOUND)
    return result


async def store_image(media, staff_id, source, *, provider=None, reference_url=None):
    if source not in {"upload", "generated", "web"}:
        raise ValueError("Invalid source for a new dish image")
    metadata = {
        "contentType": media.mime, "source": source, "status": "temp",
        "createdAt": datetime.now(timezone.utc), "createdBy": staff_id,
    }
    if media.mime == "image/png":
        metadata["width"] = int.from_bytes(media.data[16:20], "big")
        metadata["height"] = int.from_bytes(media.data[20:24], "big")
    if provider:
        metadata["provider"] = provider
    if reference_url:
        metadata["referenceUrl"] = reference_url
    filename = f"plato.{media.extension}"
    firebase_bucket = settings.FIREBASE_STORAGE_BUCKET.strip().removeprefix("gs://").rstrip("/")
    if firebase_bucket:
        image_id = ObjectId()
        metadata.update(
            status="uploading", firebaseBucket=firebase_bucket,
            firebaseObject=f"dish-images/{image_id}.{media.extension}",
        )
        # Keep a GridFS record for the public URL and lifecycle. Only Firebase stores the bytes.
        # If the upload or final update fails, the existing cleanup job can reclaim the record.
        await image_bucket().upload_from_stream_with_id(image_id, filename, b"", metadata=metadata)
        await _firebase_request(metadata, lambda blob: blob.upload_from_string(
            media.data, content_type=media.mime, if_generation_match=0, timeout=(5, 15), retry=None,
        ))
        result = await image_files().update_one(
            {"_id": image_id, "metadata.status": "uploading", "metadata.cleanupClaimed": {"$ne": True}},
            {"$set": {"metadata.status": "temp"}},
        )
        if not result.matched_count:
            raise HTTPException(503, STORAGE_UNAVAILABLE)
    else:
        image_id = await image_bucket().upload_from_stream(filename, media.data, metadata=metadata)
    return {"id": str(image_id), "imageUrl": IMAGE_PATH + str(image_id), **{
        key: metadata[key] for key in ("width", "height", "provider", "referenceUrl") if key in metadata
    }}


async def mark_image_used(image_url, session=None):
    if not image_url or not image_url.startswith(IMAGE_PATH):
        return
    image_id = image_url[len(IMAGE_PATH):]
    if not IMAGE_ID.fullmatch(image_id):
        raise HTTPException(400, NOT_FOUND)
    result = await image_files().update_one(
        {"_id": ObjectId(image_id), "metadata.status": {"$in": ["temp", "used"]},
         "metadata.cleanupClaimed": {"$ne": True}},
        {"$set": {"metadata.status": "used"}}, session=session,
    )
    if not result.matched_count:
        raise HTTPException(400, NOT_FOUND)


async def clean_temp_images(now=None):
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=24)
    files = image_files()
    old_temp = {"metadata.status": {"$in": ["temp", "uploading"]}, "metadata.createdAt": {"$lt": cutoff}}
    async for entry in files.find(old_temp, {"metadata.firebaseBucket": 1, "metadata.firebaseObject": 1}):
        query = {**old_temp, "_id": entry["_id"]}
        # Once claimed, the file can't be attached. Leave the claim retryable
        # if deleting its chunks is interrupted.
        result = await files.update_one(query, {"$set": {"metadata.cleanupClaimed": True}})
        if result.matched_count:
            metadata = entry.get("metadata", {})
            if metadata.get("firebaseBucket"):
                try:
                    await _firebase_request(
                        metadata, lambda blob: blob.delete(timeout=(5, 15), retry=None), missing_ok=True,
                    )
                except HTTPException:
                    continue
            await get_db()[f"{BUCKET}.chunks"].delete_many({"files_id": entry["_id"]})
            await files.delete_one({**query, "metadata.cleanupClaimed": True})


async def periodic_image_cleanup():
    indexed = False
    while True:
        try:
            if not indexed:
                await image_files().create_index([("metadata.status", 1), ("metadata.createdAt", 1)])
                indexed = True
            await clean_temp_images()
        except PyMongoError as error:
            logger.warning("dish-images: limpieza pendiente (%s)", type(error).__name__)
        await asyncio.sleep(3600)
