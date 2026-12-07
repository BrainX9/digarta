"""Authentication endpoints: login, logout, current user."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth import service
from digarta.auth.client_ip import client_ip
from digarta.auth.cookies import clear_auth_cookies, session_cookie_name, set_auth_cookies
from digarta.auth.dependencies import CurrentPrincipal
from digarta.core.config import Settings
from digarta.core.db import get_session
from digarta.core.deps import get_app_settings, get_now
from digarta.users.models import Role, User

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    # Longer inputs are rejected before hashing (denial of service protection).
    password: str = Field(min_length=1, max_length=1024)


class CurrentUser(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str
    role: Role
    automation_allowed: bool = Field(
        default=False, description="An admin allowed the sensitive automation actions (0.7.0)"
    )

    @classmethod
    def of(cls, user: User) -> CurrentUser:
        return cls(
            id=user.id,
            username=user.username,
            display_name=user.display_name,
            role=Role(user.role),
            automation_allowed=user.automation_allowed,
        )


DbSession = Annotated[AsyncSession, Depends(get_session)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]
Now = Annotated[datetime, Depends(get_now)]


@router.post(
    "/login",
    response_model=CurrentUser,
    responses={
        401: {"description": "Invalid credentials"},
        429: {"description": "Too many attempts"},
    },
)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: DbSession,
    settings: AppSettings,
    now: Now,
) -> CurrentUser:
    try:
        issued, user = await service.login(
            db,
            username=body.username,
            password=body.password,
            client_ip=client_ip(request, settings.trusted_proxies),
            user_agent=request.headers.get("user-agent"),
            previous_token=request.cookies.get(session_cookie_name(settings)),
            now=now,
            settings=settings,
        )
    except service.LoginThrottledError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many failed login attempts",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    except service.LoginFailedError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials") from None
    set_auth_cookies(response, settings, issued.token, issued.csrf_token)
    return CurrentUser.of(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    principal: CurrentPrincipal, response: Response, db: DbSession, settings: AppSettings
) -> None:
    await service.logout(db, principal)
    clear_auth_cookies(response, settings)


@router.get("/me", response_model=CurrentUser)
async def me(principal: CurrentPrincipal, db: DbSession) -> CurrentUser:
    user = await db.get_one(User, principal.user_id)
    return CurrentUser.of(user)
