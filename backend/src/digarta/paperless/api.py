"""Talking to the Paperless-ngx REST API (minimum Paperless-ngx 3.0, API version 10).

Responses are untrusted input: only the fields DIGARTA needs are read and validated, and
error texts from Paperless-ngx are never passed on.
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundError, OutboundErrorCode

API_VERSION: Final = 10
MINIMUM_VERSION: Final = (3, 0)
MINIMUM_VERSION_TEXT: Final = "3.0"
ACCEPT: Final = f"application/json; version={API_VERSION}"
MAX_TOKEN_LENGTH: Final = 256
TOKEN_PATTERN: Final = re.compile(rf"^[\x21-\x7e]{{1,{MAX_TOKEN_LENGTH}}}$")
# X-Version, e.g. "3.5.1"; pre-release suffixes are tolerated.
_VERSION_PATTERN: Final = re.compile(r"^v?(\d{1,4})\.(\d{1,4})(?:\.\d{1,4})?[-+.a-z0-9]{0,24}$")
_MAX_USERNAME_LENGTH: Final = 150


class PaperlessErrorCode(StrEnum):
    TOKEN_REJECTED = "token_rejected"  # noqa: S105  # nosec B105 - an error code
    UNSUPPORTED_VERSION = "unsupported_version"


class PaperlessError(Exception):
    """A check failed; ``code`` is a ``PaperlessErrorCode`` or an ``OutboundErrorCode`` value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ProfileCheck:
    username: str
    version: str


def api_url(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/api/{path.lstrip('/')}"


def parse_version(value: str) -> tuple[int, int] | None:
    match = _VERSION_PATTERN.fullmatch(value.strip().lower())
    return (int(match[1]), int(match[2])) if match else None


def _clean_text(value: str, max_length: int) -> str:
    printable = "".join(c for c in value if unicodedata.category(c)[0] != "C")
    return printable.strip()[:max_length]


async def check_token(client: OutboundClient, base_url: str, token: str) -> ProfileCheck:
    """Identify the token's user; raise ``PaperlessError`` if the token cannot be used.

    ``/api/ui_settings/`` names the user (``user.username``). ``/api/profile/`` does not, and
    it returns the token itself, so it is not used.
    """
    try:
        response = await client.request(
            "GET",
            api_url(base_url, "ui_settings/"),
            headers={"Authorization": f"Token {token}", "Accept": ACCEPT},
        )
    except OutboundError as exc:
        raise PaperlessError(exc.code.value) from None
    if response.status_code in {401, 403}:
        raise PaperlessError(PaperlessErrorCode.TOKEN_REJECTED)
    if response.status_code == 406:  # the requested API version is not supported
        raise PaperlessError(PaperlessErrorCode.UNSUPPORTED_VERSION)
    if response.status_code != 200:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    raw_version = response.headers.get("x-version", "")
    version = parse_version(raw_version)
    if version is None:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    if version < MINIMUM_VERSION:
        raise PaperlessError(PaperlessErrorCode.UNSUPPORTED_VERSION)
    try:
        profile = json.loads(response.body)
    except ValueError:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE) from None
    user = profile.get("user") if isinstance(profile, dict) else None
    username = user.get("username") if isinstance(user, dict) else None
    if not isinstance(username, str) or not _clean_text(username, _MAX_USERNAME_LENGTH):
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    return ProfileCheck(
        username=_clean_text(username, _MAX_USERNAME_LENGTH), version=raw_version.strip()[:32]
    )
