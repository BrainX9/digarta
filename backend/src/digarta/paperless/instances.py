"""Paperless-ngx instances, managed by admins only (ADR-0011)."""

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.outbound.policy import (
    Allowlist,
    OutboundError,
    Resolver,
    check_target,
    parse_url,
    system_resolver,
)
from digarta.paperless import cache
from digarta.paperless.models import PaperlessConnection, PaperlessInstance


class InstanceError(Exception):
    """``reason``: ``name_taken`` or ``invalid_url``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def normalise_base_url(url: str) -> str:
    """Scheme and host in lower case, no trailing slash; raise ``InstanceError`` if invalid."""
    try:
        parts = parse_url(url.strip())
    except OutboundError:
        raise InstanceError("invalid_url") from None
    netloc = parts.netloc.lower()
    return f"{parts.scheme}://{netloc}{parts.path.rstrip('/')}"


async def target_status(
    base_url: str, allowlist: Allowlist, resolver: Resolver = system_resolver
) -> str:
    """``ok`` if the instance may be contacted now, otherwise the reason (a hint for admins)."""
    try:
        await check_target(base_url, allowlist, resolver)
    except OutboundError as exc:
        return exc.code.value
    return "ok"


async def list_instances(db: AsyncSession) -> list[tuple[PaperlessInstance, int]]:
    """All instances with their number of connections, by name."""
    counts = (
        select(PaperlessConnection.instance_id, func.count().label("connections"))
        .group_by(PaperlessConnection.instance_id)
        .subquery()
    )
    rows = await db.execute(
        select(PaperlessInstance, func.coalesce(counts.c.connections, 0))
        .outerjoin(counts, counts.c.instance_id == PaperlessInstance.id)
        .order_by(PaperlessInstance.name, PaperlessInstance.id)
    )
    return [(instance, int(count)) for instance, count in rows.all()]


async def _commit(db: AsyncSession) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "uq_paperless_instances_name" in str(exc.orig):
            raise InstanceError("name_taken") from None
        raise


async def create_instance(
    db: AsyncSession, principal: Principal, *, name: str, base_url: str
) -> PaperlessInstance:
    instance = PaperlessInstance(id=uuid.uuid7(), name=name, base_url=normalise_base_url(base_url))
    db.add(instance)
    await record_event(
        db,
        action="paperless_instance.create",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_instance",
        object_id=str(instance.id),
    )
    await _commit(db)
    return instance


async def update_instance(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    *,
    name: str | None,
    base_url: str | None,
) -> PaperlessInstance:
    """Rename or move an instance. A new URL resets the last check of every connection."""
    instance = await db.get(PaperlessInstance, instance_id)
    if instance is None:
        raise ObjectNotFoundError
    changed: list[str] = []
    if name is not None and name != instance.name:
        instance.name = name
        changed.append("name")
    if base_url is not None:
        normalised = normalise_base_url(base_url)
        if normalised != instance.base_url:
            instance.base_url = normalised
            changed.append("base_url")
            await db.execute(
                update(PaperlessConnection)
                .where(PaperlessConnection.instance_id == instance.id)
                .values(
                    paperless_username=None,
                    paperless_version=None,
                    checked_at=None,
                    last_error=None,
                )
            )
            # Another server: cached metadata no longer applies.
            connection_ids = list(
                await db.scalars(
                    select(PaperlessConnection.id).where(
                        PaperlessConnection.instance_id == instance.id
                    )
                )
            )
            await cache.clear(db, connection_ids)
    if not changed:
        return instance
    await record_event(
        db,
        action="paperless_instance.update",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_instance",
        object_id=str(instance.id),
        details={"field": ",".join(changed)},
    )
    await _commit(db)
    await db.refresh(instance)
    return instance


async def delete_instance(db: AsyncSession, principal: Principal, instance_id: uuid.UUID) -> None:
    """Remove an instance and, through the foreign key, every user's connection to it."""
    instance = await db.get(PaperlessInstance, instance_id)
    if instance is None:
        raise ObjectNotFoundError
    await db.delete(instance)
    await record_event(
        db,
        action="paperless_instance.delete",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_instance",
        object_id=str(instance_id),
    )
    await db.commit()
