"""
Seed script: Inserts real Miski Wasi carta data into MongoDB.
Run from the backend root:  python -m scripts.seed_carta
"""
import asyncio
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from app.db.mongo import col_items, col_menus, col_extras


def today_lima() -> str:
    try:
        return datetime.now(ZoneInfo("America/Lima")).date().isoformat()
    except Exception:
        return datetime.now().date().isoformat()


# ──────────────────────────────────────────
# ITEMS DE LA CARTA
# ──────────────────────────────────────────
ENTRADAS = [
    {
        "id": "entrada_caldo_mote",
        "name": "Caldo de Mote",
        "price": 0,
        "category": "entrada",
        "menuType": "menu_diario",
        "description": "Sopa tradicional con mote pelado",
    },
    {
        "id": "entrada_papa_rellena",
        "name": "Papa Rellena",
        "price": 0,
        "category": "entrada",
        "menuType": "menu_diario",
        "description": "Papa rellena de carne dorada al punto",
    },
    {
        "id": "entrada_tamal_zarza",
        "name": "Tamal con Zarza Criolla",
        "price": 0,
        "category": "entrada",
        "menuType": "menu_diario",
        "description": "Tamal peruano acompañado de zarza criolla",
    },
    {
        "id": "entrada_ensalada_mixta",
        "name": "Ensalada Mixta",
        "price": 0,
        "category": "entrada",
        "menuType": "menu_diario",
        "description": "Ensalada fresca del día",
    },
]

FONDOS = [
    {
        "id": "fondo_spaghetti_huancaina",
        "name": "Spaghetti a la Huancaína con Lomo al Jugo",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Spaghetti bañado en salsa huancaína con trozos de lomo",
    },
    {
        "id": "fondo_garbanzos_pollo",
        "name": "Garbanzos con Pollo a la Olla",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Guiso casero de garbanzos con pollo",
    },
    {
        "id": "fondo_cau_cau",
        "name": "Cau Cau",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Clásico cau cau peruano con mondongo y papas",
    },
    {
        "id": "fondo_pechuga_plancha",
        "name": "Pechuga a la Plancha",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Pechuga de pollo a la plancha con guarnición",
    },
    {
        "id": "fondo_pechuga_panko",
        "name": "Pechuga de Pollo al Panko con Salsa Teriyaki",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Pechuga empanizada en panko con salsa teriyaki casera",
    },
    {
        "id": "fondo_milanesa",
        "name": "Milanesa",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Milanesa dorada crujiente",
    },
    {
        "id": "fondo_higado_frito",
        "name": "Hígado Frito",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Hígado de res frito con cebolla",
    },
    {
        "id": "fondo_pollo_horno",
        "name": "Pollo al Horno",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Pollo horneado con especias",
    },
    {
        "id": "fondo_filete_romana",
        "name": "Filete de Pollo a la Romana",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Filete de pollo empanizado estilo romano",
    },
    {
        "id": "fondo_chuleta_dorada",
        "name": "Chuleta Dorada",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Chuleta de cerdo dorada al punto",
    },
    {
        "id": "fondo_filete_bbq",
        "name": "Filete de Pollo a la BBQ",
        "price": 0,
        "category": "fondo",
        "menuType": "menu_diario",
        "description": "Filete de pollo bañado en salsa BBQ casera",
    },
]

BEBIDAS = [
    {
        "id": "bebida_chicha",
        "name": "Chicha Morada",
        "price": 0,
        "category": "bebida",
        "menuType": "menu_diario",
        "surcharge": 0,
        "description": "Chicha morada natural",
    },
    {
        "id": "bebida_limonada",
        "name": "Limonada",
        "price": 0,
        "category": "bebida",
        "menuType": "menu_diario",
        "surcharge": 0,
        "description": "Limonada natural",
    },
    {
        "id": "bebida_maracuya",
        "name": "Jugo de Maracuyá",
        "price": 0,
        "category": "bebida",
        "menuType": "menu_diario",
        "surcharge": 0,
        "description": "Jugo de maracuyá natural",
    },
]

GLOBAL_EXTRAS = [
    {
        "id": "extra_cubiertos",
        "name": "Cuchillo y tenedor descartable",
        "price": 0,
        "imageUrl": "",
        "description": "Cubiertos desechables",
        "isGlobal": True,
        "isActive": True,
    },
    {
        "id": "extra_aji",
        "name": "Ají extra",
        "price": 1,
        "imageUrl": "",
        "description": "Porción extra de ají",
        "isGlobal": True,
        "isActive": True,
    },
]


async def main():
    now = int(time.time())
    today = today_lima()

    print("[*] Limpiando colecciones...")
    await col_items().delete_many({})
    await col_menus().delete_many({})
    await col_extras().delete_many({})

    all_items = []
    for item in ENTRADAS + FONDOS + BEBIDAS:
        doc = {
            **item,
            "imageUrl": "",
            "allowedExtras": [],
            "surcharge": item.get("surcharge", 0),
            "createdAt": now,
            "stats": {"numRequests": 0},
        }
        all_items.append(doc)

    print(f"[+] Insertando {len(all_items)} items...")
    if all_items:
        await col_items().insert_many(all_items)

    # -- Extras --
    extras_docs = []
    for ex in GLOBAL_EXTRAS:
        extras_docs.append({
            **ex,
            "disabledDates": [],
            "createdAt": now,
            "stats": {"numRequests": 0},
        })
    if extras_docs:
        await col_extras().insert_many(extras_docs)
        print(f"[+] Insertados {len(extras_docs)} extras")

    # -- Menu del Dia --
    menu_doc = {
        "id": f"menu_{today}",
        "name": "Menu del Dia",
        "date": today,
        "price": 12.0,
        "deliveryFee": 5.0,
        "isActive": True,
        "createdAt": now,
        "updatedAt": now,
        "courses": {
            "entrada": [e["id"] for e in ENTRADAS],
            "fondo": [f["id"] for f in FONDOS],
            "bebida": [b["id"] for b in BEBIDAS],
        },
        "carta": [],
        "extras": [e["id"] for e in GLOBAL_EXTRAS],
        "stats": {"numOrders": 0},
    }
    await col_menus().insert_one(menu_doc)
    print(f"[+] Menu del dia creado para {today} -- S/ {menu_doc['price']}")

    print("")
    print("[OK] Seed completado exitosamente!")
    print(f"   - {len(ENTRADAS)} entradas")
    print(f"   - {len(FONDOS)} platos de fondo")
    print(f"   - {len(BEBIDAS)} bebidas")
    print(f"   - {len(GLOBAL_EXTRAS)} extras")
    print(f"   - 1 menu del dia activo")


if __name__ == "__main__":
    asyncio.run(main())
