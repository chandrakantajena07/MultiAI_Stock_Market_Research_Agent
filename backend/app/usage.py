"""Per-user daily limits for expensive endpoints, counted in the database so every instance sees the same numbers."""

from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import UsageEvent


def start_of_utc_day() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)


def enforce_daily_limit(db: Session, user_id: int, action: str, limit: int, label: str) -> None:
    """Raise 429 when the user already used `limit` of this action today (UTC); otherwise record one use."""
    if limit > 0:
        used = db.scalar(select(func.count()).select_from(UsageEvent).where(
            UsageEvent.user_id == user_id, UsageEvent.action == action, UsageEvent.created_at >= start_of_utc_day()
        )) or 0
        if used >= limit:
            raise HTTPException(status_code=429, detail=f"Daily limit reached: {limit} {label} per day. It resets at 00:00 UTC.")
    db.add(UsageEvent(user_id=user_id, action=action))
    db.flush()
