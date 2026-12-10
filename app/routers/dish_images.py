import time

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from gridfs.errors import NoFile

from app.core.admin_auth import require_role
from app.db.mongo import col_sessions
from app.services.dish_image_media import FORM_ERROR, image_form
from app.services.dish_image_providers import (
    GENERATION_ERROR, ProviderUnavailable, generate_images,
)
from app.services.dish_image_store import IMAGE_ID, NOT_FOUND, image_bucket, store_image

router = APIRouter(tags=["dish-images"])
admin = require_role("admin")


async def _take_generation_slot(session_id):
    limit = 20
    hour = int(time.time()) // 3600
    hour_field, count_field = "dishImageGenerationHour", "dishImageGenerationCount"
    result = await col_sessions().update_one(
        {"_id": session_id, "$or": [{hour_field: {"$ne": hour}}, {count_field: {"$lt": limit}}]},
        [{"$set": {
            hour_field: hour, count_field: {"$cond": [
                {"$eq": [f"${hour_field}", hour]}, {"$add": [f"${count_field}", 1]}, 1,
            ]},
        }}],
    )
    if not result.matched_count:
        raise HTTPException(
            429, f"Alcanzaste el límite de {limit} solicitudes en esta hora. Intenta de nuevo más tarde.",
            headers={"Retry-After": str((hour + 1) * 3600 - int(time.time()))},
        )


def _multipart_body(properties, required):
    return {"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "properties": properties, "required": required,
    }}}}}


FILE = {"type": "string", "format": "binary"}


@router.post("/api/admin/images", status_code=201, openapi_extra=_multipart_body({"file": FILE}, ["file"]))
async def upload(request: Request, session=Depends(admin)):
    fields, files = await image_form(request, 1)
    if fields or [name for name, _ in files] != ["file"]:
        raise HTTPException(400, "Adjunta una sola foto en el campo «file».")
    return await store_image(files[0][1], session["staffId"], "upload")


@router.post("/api/admin/images/generate", status_code=201, openapi_extra=_multipart_body({
    "dishName": {"type": "string"}, "prompt": {"type": "string"},
    "references[]": {"type": "array", "items": FILE, "maxItems": 3},
    "count": {"type": "integer", "minimum": 1, "maximum": 2, "default": 1},
}, ["dishName"]))
async def generate(request: Request, session=Depends(admin)):
    fields, files = await image_form(request, 3)
    if fields.keys() - {"dishName", "prompt", "count"} or any(
        name not in {"references[]", "references"} for name, _ in files
    ):
        raise HTTPException(400, FORM_ERROR)
    dish_name, prompt = fields.get("dishName", ""), fields.get("prompt", "")
    count = fields.get("count", "1")
    if not 1 <= len(dish_name) <= 120 or len(prompt) > 600 or count not in {"1", "2"}:
        raise HTTPException(400, "Revisa el nombre del plato, la descripción (hasta 600 caracteres) y la cantidad de fotos.")
    await _take_generation_slot(session["_id"])
    try:
        provider, results = await generate_images(dish_name, prompt, [media for _, media in files], int(count))
    except ProviderUnavailable:
        raise HTTPException(502, GENERATION_ERROR) from None
    return [await store_image(media, session["staffId"], "generated", provider=provider) for media in results]


def _cache_headers(image_id):
    return {"ETag": f'"{image_id}"', "Cache-Control": "public, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff"}


def _matches_etag(request, headers):
    return any(tag.strip().removeprefix("W/") in {"*", headers["ETag"]}
               for tag in request.headers.get("if-none-match", "").split(","))


@router.get("/api/images/{image_id}")
async def image(image_id: str, request: Request):
    if not IMAGE_ID.fullmatch(image_id):
        raise HTTPException(404, NOT_FOUND)
    try:
        stream = await image_bucket().open_download_stream(ObjectId(image_id))
    except NoFile:
        raise HTTPException(404, NOT_FOUND) from None
    if stream.metadata.get("cleanupClaimed"):
        raise HTTPException(404, NOT_FOUND)
    headers = _cache_headers(image_id.lower())
    if _matches_etag(request, headers):
        return Response(status_code=304, headers=headers)

    async def chunks():
        while chunk := await stream.readchunk():
            yield chunk

    return StreamingResponse(chunks(), media_type=stream.metadata["contentType"],
                             headers={**headers, "Content-Length": str(stream.length)})
