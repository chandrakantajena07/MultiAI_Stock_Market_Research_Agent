"""Database engine. Hosted Postgres (Neon/Supabase pooled URL) in production, SQLite fallback for local development."""

from collections.abc import Generator
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import NullPool

from .config import running_on_vercel, settings

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "db", "postgres", ""}
SQLITE_FALLBACK = f"sqlite:///{(Path(__file__).resolve().parent.parent / 'local.db').as_posix()}"


class Base(DeclarativeBase):
    pass


def normalize_database_url(url: str, *, production: bool = False) -> str:
    """postgres:// and postgresql:// -> postgresql+psycopg://; sslmode=require for remote hosts unless already set."""
    url = url.strip()
    if not url:
        if production:
            raise RuntimeError("DATABASE_URL must be set in production")
        return SQLITE_FALLBACK
    if url.startswith("sqlite"):
        if production:
            raise RuntimeError("SQLite is not supported in production: set DATABASE_URL to a hosted Postgres URL")
        return url
    for prefix in ("postgres://", "postgresql://", "postgresql+psycopg2://", "postgresql+asyncpg://"):
        if url.startswith(prefix):
            url = "postgresql+psycopg://" + url[len(prefix):]
            break
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL connection string")
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    if (parts.hostname or "") not in LOCAL_HOSTS and "sslmode" not in query:
        query["sslmode"] = "require"
    return urlunsplit(parts._replace(query=urlencode(query)))


def make_engine(url: str, *, serverless: bool) -> Engine:
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    options: dict = {"pool_pre_ping": True, "connect_args": {"connect_timeout": 10}}
    if serverless:
        options["poolclass"] = NullPool  # each invocation opens and closes; the provider's pooler does the pooling
    else:
        options.update(pool_size=5, max_overflow=5, pool_recycle=300)
    return create_engine(url, **options)


DATABASE_URL = normalize_database_url(settings.database_url, production=settings.is_production)
engine = make_engine(DATABASE_URL, serverless=running_on_vercel())
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
