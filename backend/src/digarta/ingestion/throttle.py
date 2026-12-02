"""Upload rate limiting per user (#14); retries count against the same limit (#24)."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from digarta.core import throttle
from digarta.core.config import Settings
from digarta.ingestion.models import UploadThrottle

UploadThrottledError = throttle.ThrottledError


def _window(settings: Settings) -> timedelta:
    return timedelta(minutes=settings.upload_rate_window_minutes)


async def register_attempt(
    db: AsyncSession, user_id: uuid.UUID, *, now: datetime, settings: Settings
) -> None:
    """Count one attempt and commit, or raise ``UploadThrottledError`` without counting."""
    await throttle.register_attempt(
        db,
        UploadThrottle,
        user_id,
        now=now,
        limit=settings.upload_rate_limit,
        window=_window(settings),
    )


async def purge_stale_upload_throttles(
    db: AsyncSession, *, now: datetime, settings: Settings
) -> int:
    return await throttle.purge_stale(db, UploadThrottle, now=now, window=_window(settings))
