"""DB-backed cache shared by every serverless instance: provider responses (TTL by data type) and report exports.

A cache failure never fails a request: the call goes through to the provider instead.
"""

import functools
import hashlib
import inspect
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any, TypeVar

from pydantic import BaseModel
from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import settings
from .models import DataCacheEntry, utc_now

logger = logging.getLogger(__name__)
Model = TypeVar("Model", bound=BaseModel)

# Overridable for tests; None means app.db.SessionLocal (imported lazily).
cache_hooks: dict[str, Any] = {"session_factory": None, "enabled": None}

TTL_SECONDS = {
    "quote": 5 * 60,
    "prices": 15 * 60,
    "intraday": 2 * 60,
    "benchmark": 60 * 60,
    "news": 15 * 60,
    "fundamental": 60 * 60,  # includes the price history, so not longer than an hour
    "search": 24 * 60 * 60,
    "export": 7 * 24 * 60 * 60,
}


def _enabled() -> bool:
    flag = cache_hooks["enabled"]
    return settings.data_cache_enabled if flag is None else bool(flag)


def _session() -> Session:
    factory = cache_hooks["session_factory"]
    if factory is None:
        from .db import SessionLocal

        factory = SessionLocal
    return factory()


def make_key(kind: str, *parts: Any) -> str:
    raw = json.dumps([kind, *parts], default=str, sort_keys=True)
    return f"{kind}:{hashlib.sha256(raw.encode()).hexdigest()[:40]}"


def get(key: str) -> dict[str, Any] | None:
    if not _enabled():
        return None
    session = _session()
    try:
        row = session.get(DataCacheEntry, key)
        if row is None or row.expires_at <= utc_now():
            return None
        return row.payload
    except SQLAlchemyError:
        logger.warning("Cache read failed for %s", key.split(":", 1)[0])
        return None
    finally:
        session.close()


def put(key: str, kind: str, payload: dict[str, Any], ttl_seconds: int) -> None:
    if not _enabled():
        return
    session = _session()
    try:
        row = session.get(DataCacheEntry, key)
        expires = utc_now() + timedelta(seconds=ttl_seconds)
        if row is None:
            session.add(DataCacheEntry(cache_key=key, kind=kind, payload=payload, expires_at=expires))
        else:
            row.payload, row.expires_at, row.created_at = payload, expires, utc_now()
        session.execute(delete(DataCacheEntry).where(DataCacheEntry.expires_at < utc_now()))  # keep the table small
        session.commit()
    except SQLAlchemyError:
        session.rollback()
        logger.warning("Cache write failed for %s", kind)
    finally:
        session.close()


def drop(prefix_key: str) -> None:
    """Delete entries whose key starts with prefix_key (used to invalidate a report's exports)."""
    if not _enabled():
        return
    session = _session()
    try:
        session.execute(delete(DataCacheEntry).where(DataCacheEntry.cache_key.startswith(prefix_key)))
        session.commit()
    except SQLAlchemyError:
        session.rollback()
    finally:
        session.close()


def cached(kind: str | Callable[..., str]) -> Callable[[Callable[..., Model]], Callable[..., Model]]:
    """Cache a function that returns a pydantic model. kind may depend on the call (e.g. intraday vs daily)."""

    def decorate(fn: Callable[..., Model]) -> Callable[..., Model]:
        model: type[BaseModel] = inspect.signature(fn).return_annotation
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Model:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            data_kind = kind(**bound.arguments) if callable(kind) else kind
            key = make_key(f"{data_kind}.{fn.__name__}", bound.arguments)
            hit = get(key)
            if hit is not None:
                try:
                    return model.model_validate(hit)  # type: ignore[return-value]
                except ValueError:
                    pass  # an old shape: fetch again
            result = fn(*args, **kwargs)
            put(key, data_kind, result.model_dump(mode="json"), TTL_SECONDS[data_kind])
            return result

        wrapper.uncached = fn  # type: ignore[attr-defined]
        return wrapper

    return decorate
