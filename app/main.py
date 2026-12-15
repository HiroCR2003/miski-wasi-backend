import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse
from pymongo.errors import ConnectionFailure, PyMongoError

from app.core.cors import add_cors
from app.core.ws_manager import RedactOrderStreamQuery
from app.db.mongo import close_client, ping, warmup
from app.routers.catalog import router as catalog_router
from app.routers.complaints import router as complaints_router
from app.routers.orders import router as orders_router
from app.routers.order_links import router as order_links_router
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
    tasks = [
        asyncio.create_task(warmup()),
        asyncio.create_task(periodic_image_cleanup()),
        asyncio.create_task(periodic_order_reminders()),
    ]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        for result in await asyncio.gather(*tasks, return_exceptions=True):
            if isinstance(result, Exception):
                logging.getLogger(__name__).error("Falló una tarea en segundo plano (%s).", type(result).__name__)
        close_client()


app = FastAPI(title="Miski Wasi API", version="1.0.0", lifespan=lifespan)

add_cors(app)
for logger_name in ("uvicorn.error", "uvicorn.access"):
    logging.getLogger(logger_name).addFilter(RedactOrderStreamQuery())


# AutoReconnect, NetworkTimeout y ServerSelectionTimeoutError heredan de ConnectionFailure.
@app.exception_handler(ConnectionFailure)
async def mongo_connection_unavailable(request: Request | WebSocket, error: ConnectionFailure):
    logging.getLogger(__name__).warning("MongoDB no está disponible (%s).", type(error).__name__)
    if isinstance(request, WebSocket):
        await request.close(code=1013)
        return
    return JSONResponse(
        status_code=503,
        content={"detail": "El servicio se está iniciando. Intenta de nuevo en unos segundos."},
        headers={"Retry-After": "5"},
    )


@app.get("/health")
@app.get("/api/health", include_in_schema=False)
async def health():
    return {"ok": True}


@app.get("/api/health/ready", responses={503: {"description": "MongoDB no disponible"}})
@app.get("/health/ready", include_in_schema=False)
async def readiness():
    try:
        await ping()
    except (PyMongoError, TimeoutError):
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ok"}


app.include_router(catalog_router)
app.include_router(complaints_router)
app.include_router(orders_router)
app.include_router(order_links_router)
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
