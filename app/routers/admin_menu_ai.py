import time

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.admin_auth import require_role
from app.db.mongo import col_items, col_menu_item_aliases, col_sessions
from app.schemas.menu_ai import ApplyMenu, SECTIONS
from app.services.menu_ai_apply import apply_review
from app.services.menu_ai_match import CatalogMatcher
from app.services.menu_ai_media import read_menu_media
from app.services.menu_ai_providers import EXTRACTION_ERROR, MenuAIUnconfigured, ProviderUnavailable, extract_menu

router = APIRouter(prefix="/api/admin/menu-ai", tags=["admin-menu-ai"])
admin_session = require_role("admin")


async def _take_extraction_slot(session_id: str):
    hour = int(time.time()) // 3600
    same_hour = {"$eq": ["$menuAiHour", hour]}
    result = await col_sessions().update_one(
        {"_id": session_id, "$or": [{"menuAiHour": {"$ne": hour}}, {"menuAiCount": {"$lt": 20}}]},
        [{"$set": {
            "menuAiHour": hour,
            "menuAiCount": {"$cond": [same_hour, {"$add": ["$menuAiCount", 1]}, 1]},
        }}],
    )
    if not result.matched_count:
        raise HTTPException(429, "Alcanzaste 20 lecturas en esta hora. Intenta de nuevo más tarde.",
                            headers={"Retry-After": str((hour + 1) * 3600 - int(time.time()))})


@router.post("/extract", openapi_extra={"requestBody": {
    "required": True,
    "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}},
    }}},
}})
async def extract(request: Request, session=Depends(admin_session)):
    await _take_extraction_slot(session["_id"])
    media = await read_menu_media(request)
    try:
        provider, extracted = await extract_menu(media)
    except MenuAIUnconfigured as error:
        raise HTTPException(503, str(error)) from None
    except ProviderUnavailable as error:
        raise HTTPException(502, str(error) or EXTRACTION_ERROR) from None

    items = await col_items().find({}, {"_id": 0, "id": 1, "name": 1, "category": 1, "menuType": 1}).to_list(length=None)
    aliases = await col_menu_item_aliases().find({}, {"_id": 0, "aliasNormalized": 1, "itemId": 1}).to_list(length=None)
    matcher = CatalogMatcher(items, aliases)
    result = extracted.model_dump()
    for section, category in SECTIONS.items():
        for dish in result[section]:
            dish.update(matcher.match(dish["name"], category))
    return {"provider": provider, **result}


@router.post("/apply", dependencies=[Depends(admin_session)])
async def apply(payload: ApplyMenu):
    return await apply_review(payload)
