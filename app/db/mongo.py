from motor.motor_asyncio import AsyncIOMotorClient
from app.core.config import settings

client: AsyncIOMotorClient | None = None

def get_client() -> AsyncIOMotorClient:
    global client
    if client is None:
        client = AsyncIOMotorClient(settings.MONGO_URI)
    return client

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
