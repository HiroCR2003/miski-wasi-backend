import asyncio
from app.db.mongo import col_menus, col_items, col_extras
from app.data.catalog_seed import MENUS, ITEMS, GLOBAL_EXTRAS

async def main():
    await col_menus().delete_many({})
    await col_items().delete_many({})
    await col_extras().delete_many({})

    if MENUS:
        await col_menus().insert_many(MENUS)
    if ITEMS:
        await col_items().insert_many(ITEMS)
    if GLOBAL_EXTRAS:
        await col_extras().insert_many(GLOBAL_EXTRAS)

    print("✅ Seed catalog listo")

if __name__ == "__main__":
    asyncio.run(main())