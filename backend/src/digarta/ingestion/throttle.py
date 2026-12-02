"""Upload rate limiting per user: a fixed window stored in PostgreSQL (works across processes)."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.core.config import Settings
from digarta.ingestion.models import UploadThrottle


class UploadThrottledError(Exception):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("too many uploads")
        self.retry_after_seconds = retry_after_seconds


async def register_attempt(
    db: AsyncSession, user_id: uuid.UUID, *, now: datetime, settings: Settings
) -> None:
    """Count one attempt and commit, or raise ``UploadThrottledError`` without counting."""
    window = timedelta(minutes=settings.upload_rate_window_minutes)
    await db.execute(
        insert(UploadThrottle)
        .values(user_id=user_id, window_started_at=now, attempts=0)
        .on_conflict_do_nothing(index_elements=[UploadThrottle.user_id])
    )
    row = (
        await db.execute(
            select(UploadThrottle).where(UploadThrottle.user_id == user_id).with_for_update()
        )
    ).scalar_one()
    if now >= row.window_started_at + window:
        row.window_started_at, row.attempts = now, 0
    if row.attempts >= settings.upload_rate_limit:
        retry_after = row.window_started_at + window - now
        await db.rollback()
        raise UploadThrottledError(max(1, int(retry_after.total_seconds())))
    row.attempts += 1
    await db.commit()


async def purge_stale_upload_throttles(
    db: AsyncSession, *, now: datetime, settings: Settings
) -> int:
    cutoff = now - timedelta(minutes=settings.upload_rate_window_minutes)
    result = await db.execute(
        delete(UploadThrottle).where(UploadThrottle.window_started_at < cutoff)
    )
    return int(result.rowcount)  # type: ignore[attr-defined]
