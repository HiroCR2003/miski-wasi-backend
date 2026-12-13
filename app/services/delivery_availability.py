from app.db.mongo import col_delivery_days


class DeliveryPaused(Exception):
    def __init__(self):
        super().__init__("El delivery está pausado hoy. Puedes elegir recojo en local si está disponible.")


async def delivery_enabled(day: str) -> bool:
    config = await col_delivery_days().find_one({"_id": day}, {"enabled": 1})
    return config is None or config.get("enabled") is not False


async def set_delivery_enabled(day: str, enabled: bool) -> None:
    await col_delivery_days().update_one({"_id": day}, {"$set": {"enabled": enabled}}, upsert=True)


async def get_free_delivery_minimum() -> float | None:
    config = await col_delivery_days().find_one({"_id": "settings"}, {"freeDeliveryMinimum": 1})
    return (config or {}).get("freeDeliveryMinimum")


async def set_free_delivery_minimum(amount: float | None) -> None:
    await col_delivery_days().update_one(
        {"_id": "settings"}, {"$set": {"freeDeliveryMinimum": amount}}, upsert=True
    )
