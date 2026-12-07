"""Bearer API key authenticator (ADR-0004). No CSRF: browsers never send the header on their own."""

from datetime import datetime
from typing import Final

import structlog
from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth.api_keys import load_api_key, parse_prefix
from digarta.auth.principal import Principal, Scope
from digarta.core.config import Settings
from digarta.users.models import Role

log = structlog.get_logger(__name__)

BEARER_CHALLENGE: Final = {"WWW-Authenticate": "Bearer"}


def invalid_api_key() -> HTTPException:
    # One message for every reason: callers learn nothing about which check failed.
    return HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid API key", headers=BEARER_CHALLENGE)


class ApiKeyAuthenticator:
    """Applies only when an ``Authorization`` header is present; then it must be a valid key."""

    async def authenticate(
        self, request: Request, db: AsyncSession, *, now: datetime, settings: Settings
    ) -> Principal | None:
        header = request.headers.get("authorization")
        if header is None:
            return None
        scheme, _, key = header.partition(" ")
        key = key.strip()
        loaded = await load_api_key(db, key, now=now) if scheme.lower() == "bearer" else None
        if loaded is None:
            # Never log the key itself; the public prefix is enough to correlate.
            log.warning("api_key.rejected", key_prefix=parse_prefix(key))
            raise invalid_api_key()
        await db.commit()  # persists last_used_at
        record, user = loaded
        return Principal(
            user_id=user.id,
            username=user.username,
            role=Role(user.role),
            auth_method="api_key",
            scopes=frozenset(Scope(scope) for scope in record.scopes),
            api_key_id=record.id,
        )
