from os import getenv

from pydantic import field_validator
from pydantic_core import PydanticUseDefault
from pydantic_settings import BaseSettings, SettingsConfigDict

PRIVACY_POLICY_VERSION = "2026-12"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    APP_ENV: str = "dev"
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 3000

    CORS_ORIGINS: str | None = None

    MONGO_URI: str = "mongodb://localhost:27017"
    MONGO_DB_NAME: str = "miski_wasi"
    MONGO_SERVER_SELECTION_TIMEOUT_MS: int = 5000
    MONGO_CONNECT_TIMEOUT_MS: int = 5000
    MONGO_SOCKET_TIMEOUT_MS: int = 20000
    FIREBASE_STORAGE_BUCKET: str = ""
    FIREBASE_STORAGE_CREDENTIALS_FILE: str = ""

    PAYMENTS_MODE: str = "demo"

    ADMIN_TOKEN: str
    STAFF_PIN_KEY: str = ""
    WEB_PUSH_PUBLIC_KEY: str = ""
    WEB_PUSH_PRIVATE_KEY: str = ""
    WEB_PUSH_SUBJECT: str = ""

    OPENAI_API_KEY: str = ""
    OPENAI_MENU_MODEL: str = "gpt-6.1-terra"
    OPENAI_TRANSCRIBE_MODEL: str = "gpt-transcribe"
    GEMINI_API_KEY: str = ""
    GEMINI_MENU_MODEL: str = "gemini-3.5-flash-lite"
    OPENAI_IMAGE_MODEL: str = "gpt-image-2.5-flare"
    GEMINI_IMAGE_MODEL: str = "gemini-2.5-flash-image"
    MENU_AI_FAKE: bool = False

    # ===== EMAIL (Gmail SMTP) =====
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 465
    SMTP_USER: str               # tu gmail (ej: miskwasi@gmail.com)
    SMTP_PASS: str               # App Password (NO tu clave normal)
    EMAIL_FROM_NAME: str = "Miski Wasi"
    ADMIN_NOTIFY_EMAIL: str      # tu correo para notificaciones

    LEGAL_BUSINESS_NAME: str = "CARDENAS GAYOSO WALTER OMAR"
    LEGAL_TRADE_NAME: str = "Miski Wasi"
    LEGAL_RUC: str = "10077643210"
    LEGAL_ADDRESS: str = "Calle 1 Oeste 057, San Isidro, Lima, Perú"
    LEGAL_CONTACT_EMAIL: str = "miskiwasirestaurant@gmail.com"
    LEGAL_PHONE: str = "945 549 251"
    COMPLAINTS_NOTIFY_EMAIL: str = "miskiwasirestaurant@gmail.com"

    @field_validator("OPENAI_IMAGE_MODEL", "GEMINI_IMAGE_MODEL", mode="before")
    @classmethod
    def use_default_image_model(cls, value):
        if isinstance(value, str) and not value.strip():
            raise PydanticUseDefault()
        return value

settings = Settings(_env_file=None if getenv("APP_ENV") == "production" else ".env")
