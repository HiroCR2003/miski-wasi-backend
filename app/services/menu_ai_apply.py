from hashlib import sha256

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.db.mongo import col_items, col_menu_item_aliases, col_menus, get_client
from app.routers.admin_catalog import PublishMenuIn, UpsertItemIn, save_catalog_item, save_catalog_menu, save_catalog_photo
from app.schemas.menu_ai import ApplyMenu, ExistingDish, SECTIONS
from app.services.catalog_channels import is_drink, offers_carta, offers_menu
from app.services.menu_ai_match import CatalogMatcher, normalize_name


def _plan_review(review: ApplyMenu, items: list[dict]):
    matcher = CatalogMatcher(items, [])
    new_items, sections, selected_existing = {}, {}, set()
    photos = {}

    def change_photo(item_id, image_url):
        if image_url is not None and photos.setdefault(item_id, image_url) != image_url:
            raise HTTPException(400, "Selecciona una sola foto para cada plato del catálogo.")

    for section, category in SECTIONS.items():
        ids = []
        for selection in getattr(review, section):
            if isinstance(selection, ExistingDish):
                item_id = selection.itemId
                item = matcher.items_by_id.get(item_id)
                if not item:
                    raise HTTPException(400, "Un plato seleccionado ya no está en el catálogo.")
                eligible = offers_carta(item) if category == "carta" else offers_menu(item)
                if not eligible:
                    raise HTTPException(400, f"Revisa dónde se ofrece «{item['name']}» en Base de Platos.")
                selected_existing.add(item_id)
                change_photo(item_id, selection.imageUrl)
            else:
                draft = selection.new
                normalized = normalize_name(draft.name)
                if draft.category != category or not normalized:
                    raise HTTPException(400, "Revisa el nombre y la categoría del plato nuevo.")
                original = matcher.exact.get((category, normalized))
                if original:
                    item_id = original["id"]
                else:
                    key = sha256(f"{category}:{normalized}".encode()).hexdigest()[:32]
                    item_id = f"it_menu_ai_{key}"
                    new_items.setdefault(item_id, UpsertItemIn(
                        id=item_id, name=draft.name, description=draft.description,
                        category=category, menuType="carta" if category == "carta" else "menu_diario",
                        price=draft.price if draft.price is not None else 0,
                    ))
                if draft.imageUrl:
                    change_photo(item_id, draft.imageUrl)
            if item_id not in ids:
                ids.append(item_id)
        sections[section] = ids

    aliases = {}
    for confirmed in review.aliases:
        normalized = normalize_name(confirmed.alias)
        if not normalized or confirmed.itemId not in selected_existing:
            raise HTTPException(400, "Confirma el alias con un plato seleccionado del catálogo.")
        if aliases.setdefault(normalized, confirmed.itemId) != confirmed.itemId:
            raise HTTPException(400, "Un alias no puede identificar dos platos distintos.")
    return new_items, sections, aliases, photos


async def _apply_review(review: ApplyMenu, session=None):
    items = await col_items().find({}, {"_id": 0, "id": 1, "name": 1, "category": 1, "menuType": 1, "isActive": 1},
                                  session=session).to_list(length=None)
    new_items, sections, aliases, photos = _plan_review(review, items)
    date = review.date.isoformat()
    menu_id = review.menuId or f"menu_{date}"
    menus = col_menus()
    selector = {"id": review.menuId} if review.menuId else {"date": date}
    current = await menus.find_one(selector, sort=[("createdAt", -1), ("id", 1)], session=session)
    default_drink = review.defaultDrinkId if "defaultDrinkId" in review.model_fields_set else (current or {}).get("defaultDrinkId")
    if default_drink:
        drink = next((item for item in items if item["id"] == default_drink), None)
        if not drink or drink.get("isActive") is False or not is_drink(drink) or not offers_menu(drink):
            raise HTTPException(422, "Elige un refresco del día habilitado para menú.")
    time_prices = review.timePrices
    if time_prices is None:
        previous = current
        if previous is None and review.menuId is None:
            previous = await menus.find_one(
                {"date": {"$lt": date}}, {"timePrices": 1}, sort=[("date", -1), ("createdAt", -1)], session=session,
            )
        time_prices = (previous or {}).get("timePrices")

    payload = PublishMenuIn(
        id=current["id"] if current else menu_id,
        date=date,
        name=review.menuName,
        price=review.price,
        deliveryFee=review.deliveryCost if review.deliveryCost is not None else (current or {}).get("deliveryFee", 5),
        promoNote=review.promoNote,
        serviceHours=review.serviceHours,
        timePrices=time_prices,
        defaultDrinkId=default_drink,
        courses={category: sections[section] for section, category in SECTIONS.items() if category != "carta"},
        carta=sections["carta"],
        extras=review.extras if review.extras is not None else (current or {}).get("extras", []),
        isActive=review.activate,
    )
    for item_id, item in new_items.items():
        item.imageUrl = photos.pop(item_id, "")
        await save_catalog_item(item, insert_id=item_id, session=session)
    for item_id, image_url in photos.items():
        await save_catalog_photo(item_id, image_url, session)
    for alias, item_id in aliases.items():
        await col_menu_item_aliases().update_one(
            {"_id": alias}, {"$set": {"aliasNormalized": alias, "itemId": item_id}}, upsert=True, session=session,
        )
    return await save_catalog_menu(payload, database_id=current["_id"] if current else menu_id, session=session)


async def apply_review(review: ApplyMenu):
    client = get_client()
    topology = await client.admin.command("hello")
    for attempt in range(2):
        try:
            if topology.get("setName") or topology.get("msg") == "isdbgrid":
                async with await client.start_session() as session:
                    return await session.with_transaction(lambda transaction: _apply_review(review, transaction))
            # In standalone MongoDB the retry-safe writes commit the menu last.
            return await _apply_review(review)
        except DuplicateKeyError:
            if attempt:
                raise
