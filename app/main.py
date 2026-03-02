from fastapi import FastAPI
from app.core.cors import add_cors
from app.routers.catalog import router as catalog_router
from app.routers.orders import router as orders_router
from app.routers.payments import router as payments_router
from app.routers.admin_catalog import router as admin_catalog_router

app = FastAPI(title="Miski Wasi API", version="1.0.0")

add_cors(app)

@app.get("/api/health")
async def health():
    return {"ok": True}

app.include_router(catalog_router)
app.include_router(orders_router)
app.include_router(payments_router)
app.include_router(admin_catalog_router)