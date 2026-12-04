"""Personal API keys (FR-05, ADR-0004): creation, listing, revocation and verification.

Format: ``dgk_<prefix>_<secret>``. The prefix is public (lookup, display, audit); the
secret carries 256 bits of randomness. Only the SHA-256 of the full key is stored.
"""

import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.models import ApiKey
from digarta.auth.permissions import ObjectNotFoundError, ensure_owner
from digarta.auth.principal import Principal, Scope
from digarta.auth.tokens import matches, new_token, token_hash
from digarta.core.config import Settings
from digarta.users.models import User

KEY_MARKER: Final = "dgk"
PREFIX_LENGTH: Final = 12
_PREFIX_ALPHABET: Final = "abcdefghijklmnopqrstuvwxyz234567"
_KEY_PATTERN: Final = re.compile(
    rf"^{KEY_MARKER}_(?P<prefix>[a-z2-7]{{{PREFIX_LENGTH}}})_[A-Za-z0-9_-]{{43}}$"
)
# last_used_at is written at most this often, to avoid a database write per request.
LAST_USED_RESOLUTION: Final = timedelta(seconds=60)
# Revoked and expired keys stay visible in the list for this long.
LIST_RETENTION: Final = timedelta(days=30)


class ApiKeyLimitError(Exception):
    """The user already has the maximum number of active keys."""


@dataclass(frozen=True)
class IssuedApiKey:
    """A new key. The plain key exists only here and in the creation response."""

    key: str
    record: ApiKey


def _new_prefix() -> str:
    return "".join(secrets.choice(_PREFIX_ALPHABET) for _ in range(PREFIX_LENGTH))


def parse_prefix(key: str) -> str | None:
    """The public prefix of a well-formed key, otherwise ``None``."""
    match = _KEY_PATTERN.fullmatch(key)
    return match["prefix"] if match else None


def is_active(record: ApiKey, now: datetime) -> bool:
    return record.revoked_at is None and (record.expires_at is None or now < record.expires_at)


def _active_clause(now: datetime) -> ColumnElement[bool]:
    return (ApiKey.revoked_at.is_(None)) & (ApiKey.expires_at.is_(None) | (ApiKey.expires_at > now))


async def create_api_key(
    db: AsyncSession,
    principal: Principal,
    *,
    name: str,
    expires_in_days: int | None,
    now: datetime,
    settings: Settings,
    scopes: frozenset[Scope] = frozenset({Scope.UPLOAD}),
) -> IssuedApiKey:
    active = await db.scalar(
        select(func.count())
        .select_from(ApiKey)
        .where(ApiKey.user_id == principal.user_id, _active_clause(now))
    )
    if (active or 0) >= settings.api_keys_max_per_user:
        raise ApiKeyLimitError

    prefix = _new_prefix()
    key = f"{KEY_MARKER}_{prefix}_{new_token()}"
    record = ApiKey(
        id=uuid.uuid7(),
        user_id=principal.user_id,
        name=name,
        prefix=prefix,
        key_hash=token_hash(key),
        scopes=sorted(scope.value for scope in scopes),
        created_at=now,
        expires_at=now + timedelta(days=expires_in_days) if expires_in_days else None,
    )
    db.add(record)
    await record_event(
        db,
        action="api_key.create",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="api_key",
        object_id=str(record.id),
        details={"key_prefix": prefix, "scope": Scope.UPLOAD.value},
    )
    await db.commit()
    return IssuedApiKey(key=key, record=record)


async def list_api_keys(db: AsyncSession, user_id: uuid.UUID, *, now: datetime) -> list[ApiKey]:
    """Active keys plus keys revoked or expired within ``LIST_RETENTION``; newest first."""
    cutoff = now - LIST_RETENTION
    result = await db.scalars(
        select(ApiKey)
        .where(
            ApiKey.user_id == user_id,
            or_(ApiKey.revoked_at.is_(None), ApiKey.revoked_at > cutoff),
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > cutoff),
        )
        .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
    )
    return list(result)


async def revoke_api_key(
    db: AsyncSession, principal: Principal, key_id: uuid.UUID, *, now: datetime
) -> None:
    """Revoke one of the principal's own keys; idempotent.

    Raises ``ObjectNotFoundError`` for unknown keys and keys of other users (admins included).
    """
    record = await db.get(ApiKey, key_id)
    if record is None:
        raise ObjectNotFoundError
    ensure_owner(principal, record.user_id)
    if record.revoked_at is not None:
        return
    record.revoked_at = now
    await record_event(
        db,
        action="api_key.revoke",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="api_key",
        object_id=str(record.id),
        details={"key_prefix": record.prefix},
    )
    await db.commit()


async def load_api_key(db: AsyncSession, key: str, *, now: datetime) -> tuple[ApiKey, User] | None:
    """Return the key and its active owner if the key is valid, otherwise ``None``."""
    prefix = parse_prefix(key)
    if prefix is None:
        return None
    row = (
        await db.execute(select(ApiKey, User).join(User).where(ApiKey.prefix == prefix))
    ).one_or_none()
    if row is None:
        return None
    record, user = row
    if not matches(key, record.key_hash) or not is_active(record, now) or not user.is_active:
        return None
    if record.last_used_at is None or now - record.last_used_at >= LAST_USED_RESOLUTION:
        record.last_used_at = now
    return record, user
