import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorGridFSBucket
from pymongo.errors import PyMongoError

from app.db.mongo import get_db

BUCKET = "dish_images"
IMAGE_PATH = "/api/images/"
IMAGE_ID = re.compile(r"[0-9a-fA-F]{24}")
NOT_FOUND = "La foto ya no está disponible."
logger = logging.getLogger(__name__)


def image_bucket():
    return AsyncIOMotorGridFSBucket(get_db(), bucket_name=BUCKET)


def image_files():
    return get_db()[f"{BUCKET}.files"]


async def store_image(media, staff_id, source, *, provider=None):
    if source not in {"upload", "generated"}:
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
    image_id = await image_bucket().upload_from_stream(
        f"plato.{media.extension}", media.data, metadata=metadata,
    )
    return {"id": str(image_id), "imageUrl": IMAGE_PATH + str(image_id), **{
        key: metadata[key] for key in ("width", "height", "provider") if key in metadata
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
    old_temp = {"metadata.status": "temp", "metadata.createdAt": {"$lt": cutoff}}
    async for entry in files.find(old_temp, {"_id": 1}):
        query = {**old_temp, "_id": entry["_id"]}
        # Once claimed, the file can't be attached. Leave the claim retryable
        # if deleting its chunks is interrupted.
        result = await files.update_one(query, {"$set": {"metadata.cleanupClaimed": True}})
        if result.matched_count:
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
