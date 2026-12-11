import json
import time

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from gridfs.errors import NoFile
from pymongo import ReturnDocument

from app.core.admin_auth import require_role
from app.db.mongo import col_sessions, get_db
from app.services.dish_image_media import FORM_ERROR, image_form
from app.services.dish_image_providers import (
    GENERATION_ERROR, ProviderUnavailable, generate_images,
)
from app.services.dish_image_store import IMAGE_ID, NOT_FOUND, download_firebase_image, image_bucket, store_image
from app.services.menu_ai_media import MenuMedia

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
PLATING_DOCUMENT = {"_id": "plating-references"}
PLATING_SUMMARY = {"_id": 0, "references.id": 1, "references.name": 1}


def _plating_preferences():
    return get_db()["dish_image_preferences"]


@router.get("/api/admin/images/plating-references", dependencies=[Depends(admin)])
async def plating_references():
    document = await _plating_preferences().find_one(PLATING_DOCUMENT, PLATING_SUMMARY)
    return (document or {}).get("references", [])


@router.post("/api/admin/images/plating-references", status_code=201, dependencies=[Depends(admin)])
async def save_plating_references(request: Request):
    fields, files = await image_form(request, 3)
    try:
        names = json.loads(fields.get("names", "null"))
    except ValueError:
        names = None
    if (set(fields) != {"names"} or not files or any(field != "references[]" for field, _ in files)
            or not isinstance(names, list) or len(names) != len(files)
            or any(not isinstance(name, str) or not 1 <= len(name.strip()) <= 150 for name in names)):
        raise HTTPException(400, "Adjunta las fotos de referencia con sus nombres.")

    records = [
        {"id": str(ObjectId()), "name": name.strip(), "data": media.data, "mime": media.mime, "extension": media.extension}
        for name, (_, media) in zip(names, files)
    ]
    preferences = _plating_preferences()
    await preferences.update_one(PLATING_DOCUMENT, {"$setOnInsert": {"references": []}}, upsert=True)
    document = await preferences.find_one_and_update(
        {**PLATING_DOCUMENT, "$expr": {"$lte": [{"$size": "$references"}, 3 - len(records)]}},
        {"$push": {"references": {"$each": records}}}, projection=PLATING_SUMMARY, return_document=ReturnDocument.AFTER,
    )
    if document is None:
        raise HTTPException(409, "Puedes guardar hasta 3 referencias. Quita una para agregar otra.")
    return document["references"]


@router.delete("/api/admin/images/plating-references/{reference_id}", dependencies=[Depends(admin)])
async def remove_plating_reference(reference_id: str):
    document = await _plating_preferences().find_one_and_update(
        PLATING_DOCUMENT, {"$pull": {"references": {"id": reference_id}}},
        projection=PLATING_SUMMARY, return_document=ReturnDocument.AFTER,
    )
    return (document or {}).get("references", [])


@router.post("/api/admin/images", status_code=201, openapi_extra=_multipart_body({"file": FILE}, ["file"]))
async def upload(request: Request, session=Depends(admin)):
    fields, files = await image_form(request, 1)
    if fields or [name for name, _ in files] != ["file"]:
        raise HTTPException(400, "Adjunta una sola foto en el campo «file».")
    return await store_image(files[0][1], session["staffId"], "upload")


@router.post("/api/admin/images/generate", status_code=201, openapi_extra=_multipart_body({
    "dishName": {"type": "string"}, "prompt": {"type": "string"},
    "description": {"type": "string", "maxLength": 600},
    "servingDetails": {"type": "string", "maxLength": 600},
    "useSavedReferences": {"type": "string", "enum": ["1"]},
    "references[]": {"type": "array", "items": FILE, "maxItems": 3},
    "count": {"type": "integer", "minimum": 1, "maximum": 2, "default": 1},
}, ["dishName"]))
async def generate(request: Request, session=Depends(admin)):
    fields, files = await image_form(request, 3)
    if fields.keys() - {"dishName", "description", "servingDetails", "prompt", "count", "referenceMode", "useSavedReferences"} or any(
        name not in {"references[]", "references"} for name, _ in files
    ):
        raise HTTPException(400, FORM_ERROR)
    dish_name, prompt = fields.get("dishName", ""), fields.get("prompt", "")
    description = fields.get("description", "")
    serving_details = fields.get("servingDetails", "")
    count = fields.get("count", "1")
    if fields.get("referenceMode") not in {None, "auto"}:
        raise HTTPException(400, "La generación usa los datos del plato y las referencias que adjuntes.")
    if not 1 <= len(dish_name) <= 120 or max(len(prompt), len(description), len(serving_details)) > 600 or count not in {"1", "2"}:
        raise HTTPException(400, "Revisa el nombre del plato, la descripción (hasta 600 caracteres) y la cantidad de fotos.")
    await _take_generation_slot(session["_id"])
    references = [media for _, media in files]
    if not references and fields.get("useSavedReferences") == "1":
        document = await _plating_preferences().find_one(PLATING_DOCUMENT)
        references = [
            MenuMedia(photo["data"], photo["mime"], photo["extension"])
            for photo in (document or {}).get("references", [])
        ]
    try:
        provider, results = await generate_images(
            dish_name, prompt, references, int(count), description=description, serving_details=serving_details,
        )
    except ProviderUnavailable as error:
        raise HTTPException(502, str(error) or GENERATION_ERROR) from None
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
    metadata = stream.metadata
    if metadata.get("cleanupClaimed") or metadata.get("status") == "uploading":
        raise HTTPException(404, NOT_FOUND)
    headers = _cache_headers(image_id.lower())
    if _matches_etag(request, headers):
        return Response(status_code=304, headers=headers)
    if metadata.get("firebaseBucket"):
        return Response(await download_firebase_image(metadata), media_type=metadata["contentType"], headers=headers)

    async def chunks():
        while chunk := await stream.readchunk():
            yield chunk

    return StreamingResponse(chunks(), media_type=metadata["contentType"],
                             headers={**headers, "Content-Length": str(stream.length)})
