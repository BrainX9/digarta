"""The only way to write audit events.

Audit details must never contain document content, credentials or free text from
untrusted sources. Details are therefore restricted to a flat mapping with allowlisted
keys and short scalar values.
"""

import re
import uuid
from collections.abc import Mapping
from enum import StrEnum
from typing import Final

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.models import AuditEvent

type DetailValue = str | int | float | bool | None

ALLOWED_DETAIL_KEYS: Final = frozenset(
    {
        "attempt",
        "auth_method",
        "client_ip",
        "count",
        "error_code",
        "external",
        "failed",
        "field",
        "input_tokens",
        "file_kind",
        "key_prefix",
        "model",
        "output_tokens",
        "previous_class",
        "privacy_class",
        "provider",
        "reason",
        "revision",
        "role",
        "scope",
        "size_bytes",
        "stage",
        "target",
        "target_user_id",
        "unchanged",
        "updated",
    }
)
MAX_DETAIL_VALUE_LENGTH: Final = 200
_ACTION_PATTERN: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,4}$")


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


class InvalidAuditEventError(ValueError):
    """Raised when an audit event would violate the content rules."""


def validate_details(details: Mapping[str, object]) -> dict[str, DetailValue]:
    cleaned: dict[str, DetailValue] = {}
    for key, value in details.items():
        if key not in ALLOWED_DETAIL_KEYS:
            msg = f"audit detail key not allowed: {key!r}"
            raise InvalidAuditEventError(msg)
        if isinstance(value, str):
            if len(value) > MAX_DETAIL_VALUE_LENGTH:
                msg = f"audit detail {key!r} exceeds {MAX_DETAIL_VALUE_LENGTH} characters"
                raise InvalidAuditEventError(msg)
        elif value is not None and not isinstance(value, int | float | bool):
            msg = f"audit detail {key!r} must be a scalar value"
            raise InvalidAuditEventError(msg)
        cleaned[key] = value
    return cleaned


async def record_event(
    session: AsyncSession,
    *,
    action: str,
    outcome: Outcome,
    actor_user_id: uuid.UUID | None = None,
    object_type: str | None = None,
    object_id: str | None = None,
    details: Mapping[str, object] | None = None,
) -> AuditEvent:
    """Add an audit event to the session; it is written with the caller's transaction."""
    if not _ACTION_PATTERN.fullmatch(action):
        msg = f"invalid audit action: {action!r}"
        raise InvalidAuditEventError(msg)
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    event = AuditEvent(
        action=action,
        outcome=outcome.value,
        actor_user_id=actor_user_id,
        object_type=object_type,
        object_id=object_id,
        request_id=request_id,
        details=validate_details(details or {}),
    )
    session.add(event)
    return event
