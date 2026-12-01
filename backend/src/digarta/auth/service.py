"""Login and logout use cases, including throttling and audit events."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth import throttle
from digarta.auth.passwords import needs_rehash, rehash, verify_password
from digarta.auth.principal import Principal
from digarta.auth.sessions import (
    IssuedSession,
    create_session,
    delete_session,
    delete_session_by_token,
)
from digarta.core.config import Settings
from digarta.users.models import User


class LoginFailedError(Exception):
    """Wrong credentials or inactive account (deliberately indistinguishable)."""


class LoginThrottledError(Exception):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("too many failed login attempts")
        self.retry_after_seconds = retry_after_seconds


async def find_user(db: AsyncSession, username: str) -> User | None:
    return await db.scalar(
        select(User).where(func.lower(User.username) == username.strip().lower())
    )


async def login(
    db: AsyncSession,
    *,
    username: str,
    password: str,
    client_ip: str | None,
    user_agent: str | None,
    previous_token: str | None,
    now: datetime,
    settings: Settings,
) -> tuple[IssuedSession, User]:
    keys = throttle.keys_for(username, client_ip, settings)
    lock = await throttle.locked_until(db, keys, now)
    if lock is not None:
        await record_event(
            db,
            action="auth.login.throttled",
            outcome=Outcome.DENIED,
            details={"client_ip": client_ip},
        )
        await db.commit()
        raise LoginThrottledError(max(1, int((lock - now).total_seconds())))

    user = await find_user(db, username)
    password_ok = verify_password(user.password_hash if user else None, password)
    if user is None or not password_ok or not user.is_active:
        await throttle.register_failure(db, keys, now, settings)
        reason = "inactive" if user is not None and password_ok else "invalid_credentials"
        await record_event(
            db,
            action="auth.login.failed",
            outcome=Outcome.FAILURE,
            actor_user_id=user.id if user else None,
            details={"client_ip": client_ip, "reason": reason},
        )
        await db.commit()
        raise LoginFailedError

    if user.password_hash is not None and needs_rehash(user.password_hash):
        user.password_hash = rehash(password)
    await throttle.reset(db, throttle.user_key(username, settings))
    if previous_token:
        await delete_session_by_token(db, previous_token)  # rotation: never reuse a session ID
    issued = await create_session(
        db, user, now=now, settings=settings, client_ip=client_ip, user_agent=user_agent
    )
    await record_event(
        db,
        action="auth.login.succeeded",
        outcome=Outcome.SUCCESS,
        actor_user_id=user.id,
        details={"client_ip": client_ip},
    )
    await db.commit()
    return issued, user


async def logout(db: AsyncSession, principal: Principal) -> None:
    if principal.session_id is not None:
        await delete_session(db, principal.session_id)
    await record_event(
        db, action="auth.logout", outcome=Outcome.SUCCESS, actor_user_id=principal.user_id
    )
    await db.commit()
