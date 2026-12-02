"""Per-user Paperless-ngx connections (ADR-0011): save, check and remove a user's token.

The token is checked against the instance before it is stored, stored only encrypted, never
returned and never logged. Checks count against a per-user rate limit.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core import throttle
from digarta.core.config import Settings
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.outbound.client import OutboundClient
from digarta.paperless.api import PaperlessError, ProfileCheck, check_token
from digarta.paperless.models import (
    PaperlessCheckThrottle,
    PaperlessConnection,
    PaperlessInstance,
)

TOKEN_UNREADABLE = "token_unreadable"  # noqa: S105  # nosec B105 - an error code


@dataclass(frozen=True)
class ConnectionContext:
    """What a token check needs besides the database."""

    box: SecretBox
    client: OutboundClient
    settings: Settings
    now: datetime


def associated_data(user_id: uuid.UUID, instance_id: uuid.UUID) -> bytes:
    return f"digarta:paperless_connection:{user_id}:{instance_id}".encode()


def decrypt_token(box: SecretBox, connection: PaperlessConnection) -> str:
    """Raises ``DecryptionError`` (other key, other row, changed data)."""
    return box.decrypt(
        connection.token_ciphertext,
        connection.key_id,
        associated_data(connection.user_id, connection.instance_id),
    )


async def list_for_user(
    db: AsyncSession, user_id: uuid.UUID
) -> list[tuple[PaperlessInstance, PaperlessConnection | None]]:
    rows = await db.execute(
        select(PaperlessInstance, PaperlessConnection)
        .outerjoin(
            PaperlessConnection,
            (PaperlessConnection.instance_id == PaperlessInstance.id)
            & (PaperlessConnection.user_id == user_id),
        )
        .order_by(PaperlessInstance.name, PaperlessInstance.id)
    )
    return [(instance, connection) for instance, connection in rows.all()]


async def _instance(db: AsyncSession, instance_id: uuid.UUID) -> PaperlessInstance:
    instance = await db.get(PaperlessInstance, instance_id)
    if instance is None:
        raise ObjectNotFoundError
    return instance


async def _own_connection(
    db: AsyncSession, user_id: uuid.UUID, instance_id: uuid.UUID
) -> PaperlessConnection | None:
    result: PaperlessConnection | None = await db.scalar(
        select(PaperlessConnection).where(
            PaperlessConnection.user_id == user_id,
            PaperlessConnection.instance_id == instance_id,
        )
    )
    return result


def _check_window(settings: Settings) -> timedelta:
    return timedelta(minutes=settings.paperless_check_rate_window_minutes)


async def count_check(
    db: AsyncSession, user_id: uuid.UUID, *, now: datetime, settings: Settings
) -> None:
    """Count one call to Paperless-ngx made on the user's behalf (``ThrottledError``)."""
    await throttle.register_attempt(
        db,
        PaperlessCheckThrottle,
        user_id,
        now=now,
        limit=settings.paperless_check_rate_limit,
        window=_check_window(settings),
    )


async def purge_stale_check_throttles(
    db: AsyncSession, *, now: datetime, settings: Settings
) -> int:
    return await throttle.purge_stale(
        db, PaperlessCheckThrottle, now=now, window=_check_window(settings)
    )


async def save_connection(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    token: str,
    context: ConnectionContext,
) -> PaperlessConnection:
    """Check ``token`` against the instance and store it encrypted.

    Raises ``ObjectNotFoundError``, ``ThrottledError`` or ``PaperlessError`` (nothing stored).
    """
    user_id = principal.user_id
    base_url = (await _instance(db, instance_id)).base_url
    await count_check(db, user_id, now=context.now, settings=context.settings)
    try:
        profile = await check_token(context.client, base_url, token)
    except PaperlessError as exc:
        await _audit(db, "save", user_id, instance_id, Outcome.FAILURE, exc.code)
        await db.commit()
        raise
    from digarta.paperless import cache  # the cache module imports this one

    connection = await _own_connection(db, user_id, instance_id)
    if connection is None:
        connection = PaperlessConnection(id=uuid.uuid7(), user_id=user_id, instance_id=instance_id)
        db.add(connection)
    else:
        # The new token may belong to another Paperless user with other permissions.
        await cache.clear(db, [connection.id])
    connection.token_ciphertext = context.box.encrypt(token, associated_data(user_id, instance_id))
    connection.key_id = context.box.key_id
    _apply(connection, profile, None, context.now)
    await cache.request_refresh(db, connection, now=context.now)
    await _audit(db, "save", user_id, instance_id, Outcome.SUCCESS, None)
    await db.commit()
    await db.refresh(connection)
    return connection


async def check_connection(
    db: AsyncSession, principal: Principal, instance_id: uuid.UUID, context: ConnectionContext
) -> PaperlessConnection:
    """Check the stored token again and record the result on the connection."""
    user_id = principal.user_id
    await count_check(db, user_id, now=context.now, settings=context.settings)
    connection = await _own_connection(db, user_id, instance_id)
    if connection is None:
        raise ObjectNotFoundError
    instance = await db.get_one(PaperlessInstance, instance_id)
    error: str | None = None
    profile: ProfileCheck | None = None
    try:
        profile = await check_token(
            context.client, instance.base_url, decrypt_token(context.box, connection)
        )
    except DecryptionError:
        error = TOKEN_UNREADABLE
    except PaperlessError as exc:
        error = exc.code
    _apply(connection, profile, error, context.now)
    outcome = Outcome.SUCCESS if error is None else Outcome.FAILURE
    await _audit(db, "check", user_id, instance_id, outcome, error)
    await db.commit()
    await db.refresh(connection)
    return connection


async def delete_connection(db: AsyncSession, principal: Principal, instance_id: uuid.UUID) -> None:
    connection = await _own_connection(db, principal.user_id, instance_id)
    if connection is None:
        raise ObjectNotFoundError
    await db.delete(connection)
    await _audit(db, "delete", principal.user_id, instance_id, Outcome.SUCCESS, None)
    await db.commit()


def _apply(
    connection: PaperlessConnection,
    profile: ProfileCheck | None,
    error: str | None,
    now: datetime,
) -> None:
    connection.checked_at = now
    connection.last_error = error
    if profile is not None:
        connection.paperless_username = profile.username
        connection.paperless_version = profile.version


async def _audit(
    db: AsyncSession,
    verb: str,
    user_id: uuid.UUID,
    instance_id: uuid.UUID,
    outcome: Outcome,
    error: str | None,
) -> None:
    await record_event(
        db,
        action=f"paperless_connection.{verb}",
        outcome=outcome,
        actor_user_id=user_id,
        object_type="paperless_instance",
        object_id=str(instance_id),
        details={"error_code": error} if error else None,
    )
