"""FastAPI dependencies for authentication, scopes and role checks."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth.api_key_auth import ApiKeyAuthenticator
from digarta.auth.principal import Authenticator, Principal, Scope
from digarta.auth.session_auth import SessionAuthenticator
from digarta.core.config import Settings
from digarta.core.db import get_session
from digarta.core.deps import get_app_settings, get_now

# Web sessions (and OIDC later). API keys are deliberately not accepted here: an endpoint
# opts in to API keys with ``require_scope`` (secure default, ADR-0004).
AUTHENTICATORS: tuple[Authenticator, ...] = (SessionAuthenticator(),)
API_KEY_AUTHENTICATOR = ApiKeyAuthenticator()

DbSession = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
Now = Annotated[datetime, Depends(get_now)]


async def _authenticate(
    authenticators: tuple[Authenticator, ...],
    request: Request,
    db: AsyncSession,
    settings: Settings,
    now: datetime,
    challenge: str,
) -> Principal:
    for authenticator in authenticators:
        principal = await authenticator.authenticate(request, db, now=now, settings=settings)
        if principal is not None:
            return principal
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "authentication required",
        headers={"WWW-Authenticate": challenge},
    )


async def current_principal(
    request: Request, db: DbSession, settings: AppSettings, now: Now
) -> Principal:
    if "authorization" in request.headers:
        # A present Authorization header is authoritative everywhere: an API key must never
        # be combined with (or silently replaced by) a session cookie.
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "API keys are not accepted here",
            headers={"WWW-Authenticate": "Session"},
        )
    return await _authenticate(AUTHENTICATORS, request, db, settings, now, "Session")


def require_scope(scope: Scope) -> Callable[..., Awaitable[Principal]]:
    """Accept a Bearer API key with ``scope`` or a web session.

    If an ``Authorization`` header is present, only the key counts (no fallback to cookies).
    """

    async def dependency(
        request: Request, db: DbSession, settings: AppSettings, now: Now
    ) -> Principal:
        principal = await _authenticate(
            (API_KEY_AUTHENTICATOR, *AUTHENTICATORS), request, db, settings, now, "Bearer"
        )
        if scope not in principal.scopes:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"scope {scope.value!r} required")
        return principal

    return dependency


async def require_admin(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin role required")
    return principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
AdminPrincipal = Annotated[Principal, Depends(require_admin)]
