from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_ENV: str = "dev"
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 3000

    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"

    MONGO_URI: str = "mongodb://localhost:27017"
    MONGO_DB_NAME: str = "miski_wasi"

    PAYMENTS_MODE: str = "demo"

    ADMIN_TOKEN: str

    # ===== EMAIL (Gmail SMTP) =====
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 465
    SMTP_USER: str               # tu gmail (ej: miskwasi@gmail.com)
    SMTP_PASS: str               # App Password (NO tu clave normal)
    EMAIL_FROM_NAME: str = "Miski Wasi"
    ADMIN_NOTIFY_EMAIL: str      # tu correo para notificaciones

settings = Settings()