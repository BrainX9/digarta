"""Login throttling per username and per client IP, stored in PostgreSQL.

Lockouts are temporary on purpose: a permanent lock would let an attacker lock out
legitimate users by guessing passwords for their accounts.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth.models import LoginThrottle
from digarta.auth.tokens import token_hash
from digarta.core.config import Settings


@dataclass(frozen=True)
class ThrottleKey:
    key: str
    limit: int


def user_key(username: str, settings: Settings) -> ThrottleKey:
    return ThrottleKey(
        token_hash(f"user:{username.strip().lower()}"), settings.login_max_failures_per_user
    )


def keys_for(username: str, client_ip: str | None, settings: Settings) -> list[ThrottleKey]:
    keys = [user_key(username, settings)]
    if client_ip:
        keys.append(ThrottleKey(token_hash(f"ip:{client_ip}"), settings.login_max_failures_per_ip))
    return keys


async def locked_until(db: AsyncSession, keys: list[ThrottleKey], now: datetime) -> datetime | None:
    """Latest active lock among the keys, or ``None``."""
    result = await db.scalars(
        select(LoginThrottle.locked_until).where(
            LoginThrottle.key.in_([k.key for k in keys]), LoginThrottle.locked_until > now
        )
    )
    return max((until for until in result if until is not None), default=None)


async def register_failure(
    db: AsyncSession, keys: list[ThrottleKey], now: datetime, settings: Settings
) -> None:
    window = timedelta(minutes=settings.login_window_minutes)
    for throttle_key in keys:
        # Create the row if needed, then lock it, so concurrent failures are all counted.
        await db.execute(
            insert(LoginThrottle)
            .values(key=throttle_key.key, failures=0, window_started_at=now)
            .on_conflict_do_nothing(index_elements=["key"])
        )
        row = (
            await db.execute(
                select(LoginThrottle).where(LoginThrottle.key == throttle_key.key).with_for_update()
            )
        ).scalar_one()
        if now - row.window_started_at >= window:
            row.failures = 0
            row.window_started_at = now
        row.failures += 1
        if row.failures >= throttle_key.limit:
            row.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            row.failures = 0
            row.window_started_at = now


async def purge_stale_throttles(db: AsyncSession, *, now: datetime, settings: Settings) -> int:
    """Delete rows whose window has passed and that carry no active lock."""
    window_cutoff = now - timedelta(minutes=settings.login_window_minutes)
    result = await db.execute(
        delete(LoginThrottle).where(
            LoginThrottle.window_started_at <= window_cutoff,
            (LoginThrottle.locked_until.is_(None)) | (LoginThrottle.locked_until <= now),
        )
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def reset(db: AsyncSession, throttle_key: ThrottleKey) -> None:
    await db.execute(delete(LoginThrottle).where(LoginThrottle.key == throttle_key.key))
