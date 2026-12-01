"""Server-side sessions: creation with rotation, idle and absolute timeout."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth.models import Session
from digarta.auth.tokens import new_token, token_hash
from digarta.core.config import Settings
from digarta.users.models import User

# last_seen_at is written at most this often, to avoid a database write per request.
LAST_SEEN_RESOLUTION: Final = timedelta(seconds=60)
MAX_USER_AGENT_LENGTH: Final = 200


@dataclass(frozen=True)
class IssuedSession:
    """A new session. The plain tokens exist only here and in the response cookies."""

    token: str
    csrf_token: str
    record: Session


async def create_session(
    db: AsyncSession,
    user: User,
    *,
    now: datetime,
    settings: Settings,
    client_ip: str | None,
    user_agent: str | None,
) -> IssuedSession:
    token, csrf_token = new_token(), new_token()
    record = Session(
        id=token_hash(token),
        user_id=user.id,
        csrf_token_hash=token_hash(csrf_token),
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(hours=settings.session_max_hours),
        client_ip=client_ip,
        user_agent=user_agent[:MAX_USER_AGENT_LENGTH] if user_agent else None,
    )
    db.add(record)
    return IssuedSession(token=token, csrf_token=csrf_token, record=record)


def _expired(record: Session, now: datetime, settings: Settings) -> bool:
    idle_limit = record.last_seen_at + timedelta(minutes=settings.session_idle_minutes)
    return now >= record.expires_at or now >= idle_limit


async def load_session(
    db: AsyncSession, token: str, *, now: datetime, settings: Settings
) -> tuple[Session, User] | None:
    """Return the valid session and its active user; delete expired or orphaned sessions."""
    row = (
        await db.execute(select(Session, User).join(User).where(Session.id == token_hash(token)))
    ).one_or_none()
    if row is None:
        return None
    record, user = row
    if _expired(record, now, settings) or not user.is_active:
        await db.delete(record)
        return None
    if now - record.last_seen_at >= LAST_SEEN_RESOLUTION:
        record.last_seen_at = now
    return record, user


async def purge_expired_sessions(db: AsyncSession, *, now: datetime, settings: Settings) -> int:
    """Delete sessions past their absolute or idle timeout; returns the number deleted."""
    idle_cutoff = now - timedelta(minutes=settings.session_idle_minutes)
    result = await db.execute(
        delete(Session).where((Session.expires_at <= now) | (Session.last_seen_at <= idle_cutoff))
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def delete_session_by_token(db: AsyncSession, token: str) -> None:
    await db.execute(delete(Session).where(Session.id == token_hash(token)))


async def delete_session(db: AsyncSession, session_id: str) -> None:
    await db.execute(delete(Session).where(Session.id == session_id))
