"""The authenticated actor and the authentication interface (OIDC and API keys plug in here)."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.core.config import Settings
from digarta.users.models import Role

type AuthMethod = Literal["session", "api_key"]


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    username: str
    role: Role
    auth_method: AuthMethod
    session_id: str | None = None

    @property
    def is_admin(self) -> bool:
        return self.role is Role.ADMIN


class Authenticator(Protocol):
    """Turns a request into a ``Principal`` or returns ``None`` if it does not apply."""

    async def authenticate(
        self, request: Request, db: AsyncSession, *, now: datetime, settings: Settings
    ) -> Principal | None: ...
