"""Metadata cache per Paperless-ngx connection (FR-40, ADR-0011, #27).

The cache is filled with the connection's own token, so it holds what that Paperless user may
see. A new token or a new instance URL empties it; refreshes run in the worker.
"""

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import structlog
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.config import Settings
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.jobs.enqueue import defer_in_transaction
from digarta.outbound.client import OutboundClient
from digarta.paperless.api import PaperlessError
from digarta.paperless.connections import TOKEN_UNREADABLE, count_check, decrypt_token
from digarta.paperless.metadata import MetadataItem, MetadataKind, fetch_all
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata

log = structlog.get_logger(__name__)

REFRESH_LOCK: Final = "paperless_metadata:{id}"
REFRESH_TIMEOUT_SECONDS: Final = 10 * 60
ENCRYPTION_UNAVAILABLE: Final = "encryption_unavailable"
REFRESH_FAILED: Final = "refresh_failed"
# The periodic refresh leaves these connections alone until the user saves a new token.
NEEDS_NEW_TOKEN: Final = ("token_rejected", TOKEN_UNREADABLE)

Factory = async_sessionmaker[AsyncSession]


def is_refreshing(connection: PaperlessConnection) -> bool:
    requested, attempted = connection.metadata_requested_at, connection.metadata_attempted_at
    return requested is not None and (attempted is None or requested > attempted)


async def request_refresh(
    db: AsyncSession, connection: PaperlessConnection, *, now: datetime
) -> None:
    """Enqueue a refresh in the caller's transaction; a waiting refresh is not duplicated."""
    from digarta.paperless.tasks import refresh_paperless_metadata  # tasks import this module

    connection.metadata_requested_at = now
    await db.flush()
    lock = REFRESH_LOCK.format(id=connection.id)
    try:
        async with db.begin_nested():
            await defer_in_transaction(
                db,
                refresh_paperless_metadata,
                queueing_lock=lock,
                lock=lock,
                connection_id=str(connection.id),
            )
    except AlreadyEnqueued:
        pass


async def request_manual_refresh(
    db: AsyncSession,
    user_id: uuid.UUID,
    instance_id: uuid.UUID,
    *,
    now: datetime,
    settings: Settings,
) -> PaperlessConnection:
    """A user asks for fresh metadata; counts against the token check rate limit."""
    await count_check(db, user_id, now=now, settings=settings)
    connection = await _own(db, user_id, instance_id)
    if connection is None:
        raise ObjectNotFoundError
    await request_refresh(db, connection, now=now)
    await db.commit()
    await db.refresh(connection)
    return connection


async def _own(
    db: AsyncSession, user_id: uuid.UUID, instance_id: uuid.UUID
) -> PaperlessConnection | None:
    result: PaperlessConnection | None = await db.scalar(
        select(PaperlessConnection).where(
            PaperlessConnection.user_id == user_id,
            PaperlessConnection.instance_id == instance_id,
        )
    )
    return result


async def clear(db: AsyncSession, connection_ids: list[uuid.UUID]) -> None:
    """Empty the caches of ``connection_ids`` in the caller's transaction."""
    if not connection_ids:
        return
    await db.execute(
        delete(PaperlessMetadata).where(PaperlessMetadata.connection_id.in_(connection_ids))
    )
    await db.execute(
        update(PaperlessConnection)
        .where(PaperlessConnection.id.in_(connection_ids))
        .values(metadata_refreshed_at=None, metadata_attempted_at=None, metadata_error=None)
    )


async def counts(
    db: AsyncSession, connection_ids: list[uuid.UUID]
) -> dict[uuid.UUID, dict[MetadataKind, int]]:
    """Number of cached entries per kind for each connection (zero for empty kinds)."""
    result = {cid: dict.fromkeys(MetadataKind, 0) for cid in connection_ids}
    if not connection_ids:
        return result
    rows = await db.execute(
        select(PaperlessMetadata.connection_id, PaperlessMetadata.kind, func.count())
        .where(PaperlessMetadata.connection_id.in_(connection_ids))
        .group_by(PaperlessMetadata.connection_id, PaperlessMetadata.kind)
    )
    for connection_id, kind, count in rows.all():
        result[connection_id][MetadataKind(kind)] = int(count)
    return result


@dataclass(frozen=True)
class CacheView:
    connection: PaperlessConnection
    items: list[PaperlessMetadata]


async def load(db: AsyncSession, user_id: uuid.UUID, instance_id: uuid.UUID) -> CacheView:
    """The user's own cache for an instance; ``ObjectNotFoundError`` without a connection."""
    connection = await _own(db, user_id, instance_id)
    if connection is None:
        raise ObjectNotFoundError
    items = list(
        await db.scalars(
            select(PaperlessMetadata)
            .where(PaperlessMetadata.connection_id == connection.id)
            .order_by(PaperlessMetadata.kind, PaperlessMetadata.name, PaperlessMetadata.id)
        )
    )
    return CacheView(connection=connection, items=items)


def _now() -> datetime:
    return datetime.now(UTC)


async def refresh(
    factory: Factory,
    connection_id: uuid.UUID,
    *,
    box: SecretBox | None,
    client: OutboundClient,
    now: Callable[[], datetime] = _now,
) -> None:
    """Fetch all metadata with the connection's token and replace the cache atomically.

    On failure the previous cache stays and ``metadata_error`` gets a code. A result fetched
    with a token or URL that changed in the meantime is discarded.
    """
    async with factory() as db:
        connection = await db.get(PaperlessConnection, connection_id)
        if connection is None:
            return
        instance = await db.get_one(PaperlessInstance, connection.instance_id)
        base_url, ciphertext = instance.base_url, connection.token_ciphertext
        token: str | None = None
        error: str | None = None
        if box is None:
            error = ENCRYPTION_UNAVAILABLE
        else:
            try:
                token = decrypt_token(box, connection)
            except DecryptionError:
                error = TOKEN_UNREADABLE

    items: list[MetadataItem] = []
    if token is not None:
        try:
            async with asyncio.timeout(REFRESH_TIMEOUT_SECONDS):
                result = await fetch_all(client, base_url, token)
            items = result.items
            if result.skipped or result.truncated or result.denied:
                await log.awarning(
                    "paperless metadata partly unusable",
                    connection_id=str(connection_id),
                    skipped=result.skipped,
                    truncated=result.truncated,
                    denied=result.denied,
                )
        except PaperlessError as exc:
            error = exc.code
        except Exception as exc:  # never leave the refresh pending forever
            await log.aerror(
                "paperless metadata refresh failed",
                connection_id=str(connection_id),
                error_type=type(exc).__name__,
            )
            error = REFRESH_FAILED

    async with factory() as db:
        row = (
            await db.execute(
                select(PaperlessConnection, PaperlessInstance.base_url)
                .join(PaperlessInstance)
                .where(PaperlessConnection.id == connection_id)
                .with_for_update(of=PaperlessConnection)
            )
        ).one_or_none()
        if row is None:
            return
        connection, current_url = row
        if connection.token_ciphertext != ciphertext or current_url != base_url:
            await log.ainfo("stale metadata discarded", connection_id=str(connection_id))
            return
        finished = now()
        requested = connection.metadata_requested_at
        if requested is not None and requested > finished:  # app and worker clocks differ
            finished = requested
        connection.metadata_attempted_at = finished
        connection.metadata_error = error
        if error is None:
            await db.execute(
                delete(PaperlessMetadata).where(PaperlessMetadata.connection_id == connection_id)
            )
            db.add_all(
                PaperlessMetadata(
                    connection_id=connection_id,
                    kind=item.kind.value,
                    paperless_id=item.paperless_id,
                    name=item.name,
                    details=item.details,
                )
                for item in items
            )
            connection.metadata_refreshed_at = finished
        await db.commit()
    await log.ainfo(
        "paperless metadata refreshed" if error is None else "paperless metadata not refreshed",
        connection_id=str(connection_id),
        items=len(items),
        error_code=error,
    )


async def request_stale_refreshes(factory: Factory, *, now: datetime, max_age: timedelta) -> int:
    """Enqueue refreshes for caches older than ``max_age`` (or never filled)."""
    async with factory() as db:
        connections = list(
            await db.scalars(
                select(PaperlessConnection).where(
                    or_(
                        PaperlessConnection.metadata_refreshed_at.is_(None),
                        PaperlessConnection.metadata_refreshed_at < now - max_age,
                    ),
                    or_(
                        PaperlessConnection.metadata_error.is_(None),
                        PaperlessConnection.metadata_error.not_in(NEEDS_NEW_TOKEN),
                    ),
                )
            )
        )
        for connection in connections:
            await request_refresh(db, connection, now=now)
        await db.commit()
    return len(connections)
