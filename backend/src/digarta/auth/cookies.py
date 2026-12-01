"""Cookie names and attributes for the session and CSRF tokens."""

from fastapi import Response

from digarta.core.config import Settings

CSRF_HEADER = "X-CSRF-Token"


def session_cookie_name(settings: Settings) -> str:
    # The __Host- prefix requires Secure, Path=/ and no Domain; browsers enforce it.
    return "__Host-digarta_session" if settings.cookie_secure else "digarta_session"


def csrf_cookie_name(settings: Settings) -> str:
    return "__Host-digarta_csrf" if settings.cookie_secure else "digarta_csrf"


def set_auth_cookies(response: Response, settings: Settings, token: str, csrf_token: str) -> None:
    max_age = settings.session_max_hours * 3600
    common = {"max_age": max_age, "secure": settings.cookie_secure, "samesite": "lax", "path": "/"}
    response.set_cookie(session_cookie_name(settings), token, httponly=True, **common)  # type: ignore[arg-type]
    # Readable by the frontend, which echoes it in the X-CSRF-Token header.
    response.set_cookie(csrf_cookie_name(settings), csrf_token, httponly=False, **common)  # type: ignore[arg-type]


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    for name in (session_cookie_name(settings), csrf_cookie_name(settings)):
        response.delete_cookie(name, path="/", secure=settings.cookie_secure, samesite="lax")
