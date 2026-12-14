import asyncio
import logging
from time import monotonic

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import timeout
from pymongo.errors import PyMongoError

from app.core.config import settings

logger = logging.getLogger("uvicorn.error.mongo")
PING_TIMEOUT_SECONDS = 3
WARMUP_TIMEOUT_SECONDS = 120
client: AsyncIOMotorClient | None = None

def get_client() -> AsyncIOMotorClient:
    global client
    if client is None:
        client = AsyncIOMotorClient(
            settings.MONGO_URI,
            serverSelectionTimeoutMS=settings.MONGO_SERVER_SELECTION_TIMEOUT_MS,
            connectTimeoutMS=settings.MONGO_CONNECT_TIMEOUT_MS,
            socketTimeoutMS=settings.MONGO_SOCKET_TIMEOUT_MS,
        )
    return client


async def ping():
    # Acota tanto la espera de la app como la operación en el hilo de Motor.
    async with asyncio.timeout(PING_TIMEOUT_SECONDS):
        with timeout(PING_TIMEOUT_SECONDS):
            await get_client().admin.command("ping")


async def warmup():
    started = monotonic()
    delay = 0.5
    try:
        async with asyncio.timeout(WARMUP_TIMEOUT_SECONDS):
            while True:
                try:
                    await ping()
                except (PyMongoError, TimeoutError):
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 5)
                else:
                    logger.info("MongoDB respondió al ping inicial en %.1f s.", monotonic() - started)
                    return
    except TimeoutError:
        logger.warning("MongoDB no respondió al ping inicial en %.1f s.", monotonic() - started)


def get_db():
    return get_client()[settings.MONGO_DB_NAME]


def close_client():
    global client
    if client is not None:
        client.close()
        client = None

# Colecciones
def col_menus():
    return get_db()["menus"]

def col_delivery_days():
    return get_db()["delivery_days"]

def col_items():
    return get_db()["items"]

def col_dish_stock():
    return get_db()["dish_stock"]

def col_menu_item_aliases():
    return get_db()["menu_item_aliases"]

def col_extras():
    return get_db()["extras"]

def col_orders():
    return get_db()["orders"]

def col_staff():
    return get_db()["staff"]

def col_sessions():
    return get_db()["sessions"]

def col_tables():
    return get_db()["tables"]

def col_pay_orders():
    return get_db()["pay_orders"]

def col_pay_charges():
    return get_db()["pay_charges"]
