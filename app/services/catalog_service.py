from app.db.mongo import col_menus, col_items, col_extras
from datetime import datetime
from zoneinfo import ZoneInfo

def today_str_lima() -> str:
    """
    Devuelve YYYY-MM-DD en zona Lima.
    Si ZoneInfo falla (p.ej. Windows sin tzdata), usa hora local como fallback.
    """
    try:
        return datetime.now(ZoneInfo("America/Lima")).date().isoformat()
    except Exception:
        return datetime.now().date().isoformat()

class CatalogService:
    async def get_menus(self):
        today_str = today_str_lima()

        # ✅ MAGIA: Solo busca menús ACTIVOS cuya fecha sea EXACTAMENTE HOY.
        # Menús del pasado o del futuro no se mostrarán al cliente.
        cursor = col_menus().find(
            {
                "isActive": True,
                "date": today_str # Exactamente la fecha de hoy
            }, 
            {"_id": 0}
        ).sort([
            ("createdAt", -1), # Si hay 2 menús hoy (ej. Económico y Ejecutivo), ordena por el más nuevo
        ])
        return await cursor.to_list(length=1000)

    async def get_items(self):
        return await col_items().find({}, {"_id": 0}).to_list(length=5000)

    async def get_extras(self):
        today_str = today_str_lima()

        # ✅ Extras:
        # - isActive != false (si no existe, se asume activo)
        # - disabledDates no contiene hoy (si no existe, pasa)
        cursor = col_extras().find(
            {
                "isActive": {"$ne": False},
                "disabledDates": {"$nin": [today_str]},
            },
            {"_id": 0}
        )
        return await cursor.to_list(length=2000)