"""Collects the sources behind a report, deduplicates them by content hash, numbers them [1], [2]... in the order
they are first cited, and saves them to source_documents."""

import hashlib
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ...models import SourceDocument
from .schemas import SourceRef


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def content_hash(source_type: str, title: str, url: str | None, provider: str | None) -> str:
    """News articles are the same source when the URL (or, without one, the headline) matches.
    Data-provider sources are the same when type, provider and URL match."""
    if source_type == "news_article":
        key = (url or "").strip().lower().rstrip("/") or f"title:{title.strip().lower()}"
    else:
        key = f"{source_type}|{(provider or '').strip().lower()}|{(url or '').strip().lower()}|{title.strip().lower()}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class SourceRegistry:
    """Assigns citation numbers. add() returns the existing number for a duplicate."""

    def __init__(self) -> None:
        self._by_hash: dict[str, SourceRef] = {}

    def add(self, source_type: str, title: str, *, url: str | None = None, provider: str | None = None,
            published_at: datetime | None = None, retrieved_at: datetime | None = None) -> int:
        digest = content_hash(source_type, title, url, provider)
        existing = self._by_hash.get(digest)
        if existing is not None:
            return existing.id
        ref = SourceRef(id=len(self._by_hash) + 1, type=source_type, title=title[:500], url=url, provider=provider,
                        published_at=published_at, retrieved_at=retrieved_at, content_hash=digest)
        self._by_hash[digest] = ref
        return ref.id

    def add_provider(self, source_type: str, title: str, source: Any) -> int | None:
        """A DataSourceInfo (provider, url, retrieved_at) from an agent output. None when the agent gave none."""
        if source is None:
            return None
        return self.add(source_type, title, url=getattr(source, "url", None), provider=getattr(source, "provider", None),
                        retrieved_at=getattr(source, "retrieved_at", None))

    @property
    def sources(self) -> list[SourceRef]:
        return sorted(self._by_hash.values(), key=lambda ref: ref.id)

    def ids(self) -> set[int]:
        return {ref.id for ref in self._by_hash.values()}


def save_sources(session: Session, task_id: int, sources: list[SourceRef]) -> None:
    """Replace the task's source_documents with this report's numbered sources. Caller commits."""
    session.execute(delete(SourceDocument).where(SourceDocument.task_id == task_id))
    for ref in sources:
        session.add(SourceDocument(
            task_id=task_id, source_number=ref.id, source_type=ref.type, title=ref.title, url=ref.url,
            provider=ref.provider, published_at=_naive_utc(ref.published_at), retrieved_at=_naive_utc(ref.retrieved_at),
            content_hash=ref.content_hash,
        ))
