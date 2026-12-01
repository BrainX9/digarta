"""FastAPI dependencies for authentication and role checks."""

from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth.principal import Authenticator, Principal
from digarta.auth.session_auth import SessionAuthenticator
from digarta.core.config import Settings
from digarta.core.db import get_session
from digarta.core.deps import get_app_settings, get_now

# API keys (M2) and OIDC (later) add authenticators here; authorisation stays unchanged.
AUTHENTICATORS: tuple[Authenticator, ...] = (SessionAuthenticator(),)


async def current_principal(
    request: Request,
    db: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    now: Annotated[datetime, Depends(get_now)],
) -> Principal:
    for authenticator in AUTHENTICATORS:
        principal = await authenticator.authenticate(request, db, now=now, settings=settings)
        if principal is not None:
            return principal
    raise HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        "authentication required",
        headers={"WWW-Authenticate": "Session"},
    )


async def require_admin(principal: Annotated[Principal, Depends(current_principal)]) -> Principal:
    if not principal.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin role required")
    return principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
AdminPrincipal = Annotated[Principal, Depends(require_admin)]
