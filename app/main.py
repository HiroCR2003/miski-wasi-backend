import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from app.core.cors import add_cors
from app.core.ws_manager import RedactOrderStreamQuery
from app.db.mongo import close_client
from app.routers.catalog import router as catalog_router
from app.routers.complaints import router as complaints_router
from app.routers.orders import router as orders_router
from app.routers.payments import router as payments_router
from app.routers.admin_catalog import router as admin_catalog_router
from app.routers.admin_menu_ai import router as admin_menu_ai_router
from app.routers.dish_images import router as dish_images_router
from app.routers.admin_staff import router as admin_staff_router
from app.routers.admin_tables import router as admin_tables_router
from app.routers.tables import router as tables_router
from app.routers.staff_tables import router as staff_tables_router
from app.routers.staff_push import router as staff_push_router
from app.routers.staff_catalog import router as staff_catalog_router
from app.services.dish_image_store import periodic_image_cleanup
from app.services.order_reminders import periodic_order_reminders


@asynccontextmanager
async def lifespan(_app):
    tasks = [asyncio.create_task(periodic_image_cleanup()), asyncio.create_task(periodic_order_reminders())]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for result in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(result, Exception):
                logging.getLogger(__name__).error("Falló una tarea periódica (%s).", type(result).__name__)
        close_client()


app = FastAPI(title="Miski Wasi API", version="1.0.0", lifespan=lifespan)

add_cors(app)
for logger_name in ("uvicorn.error", "uvicorn.access"):
    logging.getLogger(logger_name).addFilter(RedactOrderStreamQuery())

@app.get("/health")
@app.get("/api/health", include_in_schema=False)
async def health():
    return {"ok": True}

app.include_router(catalog_router)
app.include_router(complaints_router)
app.include_router(orders_router)
app.include_router(payments_router)
app.include_router(admin_catalog_router)
app.include_router(admin_menu_ai_router)
app.include_router(dish_images_router)
app.include_router(admin_staff_router)
app.include_router(admin_tables_router)
app.include_router(tables_router)
app.include_router(staff_tables_router)
app.include_router(staff_push_router)
app.include_router(staff_catalog_router)
