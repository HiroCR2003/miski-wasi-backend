from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings

def allowed_origins():
    origins = settings.CORS_ORIGINS
    if origins is None:
        origins = (
            "https://miski-wasi.web.app,https://miski-wasi.firebaseapp.com"
            if settings.APP_ENV == "production"
            else "http://localhost:5173,http://127.0.0.1:5173"
        )
    return [origin.strip() for origin in origins.split(",") if origin.strip()]


def add_cors(app):
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Table-Visit", "Retry-After"],
    )
