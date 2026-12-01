"""Cookie session authenticator with CSRF protection for state-changing requests."""

from datetime import datetime
from typing import Final

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth.cookies import CSRF_HEADER, session_cookie_name
from digarta.auth.principal import Principal
from digarta.auth.sessions import load_session
from digarta.auth.tokens import matches
from digarta.core.config import Settings
from digarta.users.models import Role

SAFE_METHODS: Final = frozenset({"GET", "HEAD", "OPTIONS"})


class SessionAuthenticator:
    async def authenticate(
        self, request: Request, db: AsyncSession, *, now: datetime, settings: Settings
    ) -> Principal | None:
        token = request.cookies.get(session_cookie_name(settings))
        if not token:
            return None
        loaded = await load_session(db, token, now=now, settings=settings)
        await db.commit()  # persists last_seen_at updates and deletions of expired sessions
        if loaded is None:
            return None
        record, user = loaded
        if request.method not in SAFE_METHODS:
            presented = request.headers.get(CSRF_HEADER, "")
            if not presented or not matches(presented, record.csrf_token_hash):
                raise HTTPException(status.HTTP_403_FORBIDDEN, "CSRF token missing or invalid")
        return Principal(
            user_id=user.id,
            username=user.username,
            role=Role(user.role),
            auth_method="session",
            session_id=record.id,
        )
