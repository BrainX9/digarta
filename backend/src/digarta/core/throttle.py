"""Per-user rate limits: a fixed window per user, stored in PostgreSQL (works across processes)."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import ForeignKey, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column


class ThrottleRow:
    """Mixin for a throttle table: attempts per user in a fixed window."""

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    window_started_at: Mapped[datetime]
    attempts: Mapped[int]


class ThrottledError(Exception):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("too many attempts")
        self.retry_after_seconds = retry_after_seconds


async def register_attempt(
    db: AsyncSession,
    model: type[ThrottleRow],
    user_id: uuid.UUID,
    *,
    now: datetime,
    limit: int,
    window: timedelta,
) -> None:
    """Count one attempt and commit, or roll back and raise ``ThrottledError`` without counting."""
    await db.execute(
        insert(model)
        .values(user_id=user_id, window_started_at=now, attempts=0)
        .on_conflict_do_nothing(index_elements=[model.user_id])
    )
    row = (
        await db.execute(select(model).where(model.user_id == user_id).with_for_update())
    ).scalar_one()
    if now >= row.window_started_at + window:
        row.window_started_at, row.attempts = now, 0
    if row.attempts >= limit:
        retry_after = row.window_started_at + window - now
        await db.rollback()
        raise ThrottledError(max(1, int(retry_after.total_seconds())))
    row.attempts += 1
    await db.commit()


async def purge_stale(
    db: AsyncSession, model: type[ThrottleRow], *, now: datetime, window: timedelta
) -> int:
    result = await db.execute(delete(model).where(model.window_started_at < now - window))
    return int(result.rowcount)  # type: ignore[attr-defined]
