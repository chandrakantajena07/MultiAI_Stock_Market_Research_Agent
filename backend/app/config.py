"""App settings from environment variables (and backend/.env locally). Production refuses unsafe defaults."""

import os

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_VERSION = "1.4.0"
DEFAULT_JWT_SECRET = "replace-this-in-production"


def running_on_vercel() -> bool:
    return bool(os.environ.get("VERCEL"))


class Settings(BaseSettings):
    environment: str = "development"  # ENVIRONMENT=production on the deployed app
    database_url: str = ""  # empty: local SQLite file (development only)
    jwt_secret_key: str = DEFAULT_JWT_SECRET
    jwt_expire_minutes: int = 60
    frontend_origin: str = "http://localhost:5173"  # kept for older .env files
    frontend_origins: str = ""  # comma-separated allowed browser origins; overrides frontend_origin
    cookie_samesite: str = "lax"  # "none" only when the frontend is on another site (forces Secure)
    google_client_id: str = ""
    admin_secret: str = ""  # enables POST /api/admin/init-db when set
    auto_create_tables: bool | None = None  # default: on in development, off in production
    research_daily_limit: int = 25  # research runs per user per UTC day; 0 = unlimited
    regenerate_daily_limit: int = 50  # report regenerations per user per UTC day; 0 = unlimited
    max_request_bytes: int = 1_000_000
    data_cache_enabled: bool = True
    provider_timeout_seconds: float = 20.0
    provider_retries: int = 1  # extra attempts after the first, for transient Yahoo Finance errors

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def is_production(self) -> bool:
        return self.environment.lower() == "production" or os.environ.get("VERCEL_ENV") in ("production", "preview")

    @property
    def allowed_origins(self) -> list[str]:
        raw = self.frontend_origins or self.frontend_origin
        return [o.strip().rstrip("/") for o in raw.split(",") if o.strip() and o.strip() != "*"]

    @property
    def cookie_secure(self) -> bool:
        return self.is_production or self.cookie_samesite.lower() == "none"

    @property
    def create_tables_on_start(self) -> bool:
        return (not self.is_production) if self.auto_create_tables is None else self.auto_create_tables

    @model_validator(mode="after")
    def refuse_unsafe_production(self) -> "Settings":
        if self.cookie_samesite.lower() not in ("lax", "strict", "none"):
            raise ValueError("COOKIE_SAMESITE must be lax, strict or none")
        if self.is_production:
            if self.jwt_secret_key == DEFAULT_JWT_SECRET or len(self.jwt_secret_key) < 32:
                raise ValueError("JWT_SECRET_KEY must be a random value of at least 32 characters in production")
            if not self.database_url:
                raise ValueError("DATABASE_URL must be set in production (SQLite is for local development only)")
        return self


settings = Settings()
