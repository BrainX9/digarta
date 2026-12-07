"""The authenticated actor and the authentication interface (OIDC and API keys plug in here)."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.core.config import Settings
from digarta.users.models import Role

# "automation": an action the worker takes for the owner because of their automation rule
# (0.7.0, ADR-0019); never the result of a request.
type AuthMethod = Literal["session", "api_key", "automation"]


class Scope(StrEnum):
    """What an API key may do. Sessions have every scope."""

    UPLOAD = "upload"
    DELETE = "delete"  # delete own documents (0.2.0)


ALL_SCOPES = frozenset(Scope)


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    username: str
    role: Role
    auth_method: AuthMethod
    session_id: str | None = None
    scopes: frozenset[Scope] = ALL_SCOPES
    # 0.7.0 (ADR-0019): the API key this request was authenticated with; set only by the
    # API key authenticator, never from anything the client sends.
    api_key_id: uuid.UUID | None = None

    @property
    def is_admin(self) -> bool:
        return self.role is Role.ADMIN


class Authenticator(Protocol):
    """Turns a request into a ``Principal`` or returns ``None`` if it does not apply."""

    async def authenticate(
        self, request: Request, db: AsyncSession, *, now: datetime, settings: Settings
    ) -> Principal | None: ...
