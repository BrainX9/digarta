"""Talking to the Paperless-ngx REST API (minimum Paperless-ngx 3.0, API version 10).

Responses are untrusted input: only the fields DIGARTA needs are read and validated, and
error texts from Paperless-ngx are never passed on.
"""

import json
import re
import unicodedata
from collections.abc import Mapping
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
    # 403: the token is valid, but its user may not read this endpoint.
    PERMISSION_DENIED = "permission_denied"
    # 400: Paperless-ngx refused the values (its error text is not passed on).
    REJECTED = "rejected"
    # The next page repeated entries already read: page parameters do not reach Paperless-ngx
    # (seen behind a reverse proxy that drops the query string).
    PAGINATION_IGNORED = "pagination_ignored"
    # 404: the document (or its thumbnail) does not exist (any more) for this token.
    NOT_FOUND = "not_found"


class PaperlessError(Exception):
    """A check failed; ``code`` is a ``PaperlessErrorCode`` or an ``OutboundErrorCode`` value."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ProfileCheck:
    username: str | None
    version: str


def api_url(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}/api/{path.lstrip('/')}"


def parse_version(value: str) -> tuple[int, int] | None:
    match = _VERSION_PATTERN.fullmatch(value.strip().lower())
    return (int(match[1]), int(match[2])) if match else None


def clean_text(value: str, max_length: int) -> str:
    """Remove control and format characters, trim, and cut to ``max_length``."""
    printable = "".join(c for c in value if unicodedata.category(c)[0] != "C")
    return printable.strip()[:max_length]


async def get_json(
    client: OutboundClient,
    base_url: str,
    path: str,
    token: str,
    params: Mapping[str, str | int] | None = None,
) -> tuple[object, str]:
    """GET an API path; return the parsed body and the ``X-Version`` header.

    Raises ``PaperlessError`` with a code for every unusable answer.
    """
    try:
        response = await client.request(
            "GET",
            api_url(base_url, path),
            headers={"Authorization": f"Token {token}", "Accept": ACCEPT},
            params=params,
        )
    except OutboundError as exc:
        raise PaperlessError(exc.code.value) from None
    if response.status_code == 401:
        raise PaperlessError(PaperlessErrorCode.TOKEN_REJECTED)
    if response.status_code == 403:
        raise PaperlessError(PaperlessErrorCode.PERMISSION_DENIED)
    if response.status_code == 406:  # the requested API version is not supported
        raise PaperlessError(PaperlessErrorCode.UNSUPPORTED_VERSION)
    if response.status_code != 200:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    try:
        body: object = json.loads(response.body)
    except ValueError:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE) from None
    return body, response.headers.get("x-version", "")


async def send_json(
    client: OutboundClient,
    base_url: str,
    method: str,
    path: str,
    token: str,
    body: object,
    params: Mapping[str, str | int] | None = None,
) -> object:
    """POST, PATCH or DELETE (``body`` None) a request; return the parsed answer (200 or 201).

    Raises ``PaperlessError``; a 400 becomes ``rejected`` without Paperless-ngx's message.
    """
    try:
        response = await client.request(
            method,
            api_url(base_url, path),
            headers={"Authorization": f"Token {token}", "Accept": ACCEPT},
            params=params,
            json_body=body,
        )
    except OutboundError as exc:
        raise PaperlessError(exc.code.value) from None
    if response.status_code == 400:
        raise PaperlessError(PaperlessErrorCode.REJECTED)
    if response.status_code in {401, 403, 406}:
        raise PaperlessError(
            {
                401: PaperlessErrorCode.TOKEN_REJECTED,
                403: PaperlessErrorCode.PERMISSION_DENIED,
                406: PaperlessErrorCode.UNSUPPORTED_VERSION,
            }[response.status_code]
        )
    if response.status_code not in {200, 201}:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    try:
        answer: object = json.loads(response.body)
    except ValueError:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE) from None
    return answer


async def check_token(client: OutboundClient, base_url: str, token: str) -> ProfileCheck:
    """Check that the token works and the version is supported; find the user name if allowed.

    ``/api/profile/`` answers for every signed-in Paperless user, so it decides whether the
    token is valid and supplies the version; nothing from its body is used (it repeats the
    token). The user name comes from ``/api/ui_settings/``, which needs the "view UI settings"
    permission; without it the name stays unknown.
    """
    try:
        _, raw_version = await get_json(client, base_url, "profile/", token)
    except PaperlessError as exc:
        if exc.code == PaperlessErrorCode.PERMISSION_DENIED:
            raise PaperlessError(PaperlessErrorCode.TOKEN_REJECTED) from None
        raise
    version = parse_version(raw_version)
    if version is None:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    if version < MINIMUM_VERSION:
        raise PaperlessError(PaperlessErrorCode.UNSUPPORTED_VERSION)
    try:
        settings, _ = await get_json(client, base_url, "ui_settings/", token)
    except PaperlessError as exc:
        if exc.code != PaperlessErrorCode.PERMISSION_DENIED:
            raise
        settings = None
    return ProfileCheck(username=_username(settings), version=raw_version.strip()[:32])


async def current_user_id(client: OutboundClient, base_url: str, token: str) -> int | None:
    """The Paperless-ngx user ID of the token (``/api/ui_settings/``), ``None`` if not allowed.

    Other errors raise ``PaperlessError``.
    """
    try:
        settings, _ = await get_json(client, base_url, "ui_settings/", token)
    except PaperlessError as exc:
        if exc.code == PaperlessErrorCode.PERMISSION_DENIED:
            return None
        raise
    user = settings.get("user") if isinstance(settings, dict) else None
    user_id = user.get("id") if isinstance(user, dict) else None
    return user_id if isinstance(user_id, int) and not isinstance(user_id, bool) else None


def _username(ui_settings: object) -> str | None:
    user = ui_settings.get("user") if isinstance(ui_settings, dict) else None
    username = user.get("username") if isinstance(user, dict) else None
    if not isinstance(username, str):
        return None
    return clean_text(username, _MAX_USERNAME_LENGTH) or None


# Thumbnails (0.6.5): only these image formats, recognised by their first bytes.
MAX_IMAGE_BYTES: Final = 2 * 1024 * 1024
# 0.10.0: the document shown next to an invoice; larger ones are opened in Paperless-ngx.
MAX_DOCUMENT_BYTES: Final = 64 * 1024 * 1024
_IMAGE_SIGNATURES: Final = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)


def image_type(body: bytes) -> str | None:
    """The media type of a PNG, JPEG or WebP image, judged by its content, else ``None``."""
    if len(body) >= 12 and body[:4] == b"RIFF" and body[8:12] == b"WEBP":
        return "image/webp"
    for signature, media_type in _IMAGE_SIGNATURES:
        if body.startswith(signature):
            return media_type
    return None


async def get_image(client: OutboundClient, base_url: str, path: str, token: str) -> bytes:
    """GET an image (a thumbnail), at most ``MAX_IMAGE_BYTES``; check ``image_type`` before use.

    Raises ``PaperlessError`` like ``get_json``; 404 becomes ``not_found``.
    """
    return await get_file(client, base_url, path, token, max_bytes=MAX_IMAGE_BYTES)


def is_pdf(body: bytes) -> bool:
    """True if ``body`` starts like a PDF (the header may follow a few junk bytes)."""
    return b"%PDF-" in body[:1024]


async def get_file(
    client: OutboundClient, base_url: str, path: str, token: str, *, max_bytes: int
) -> bytes:
    """GET a binary answer of at most ``max_bytes``; the caller checks what it is.

    Raises ``PaperlessError`` like ``get_json``; 404 becomes ``not_found``.
    """
    try:
        response = await client.request(
            "GET",
            api_url(base_url, path),
            headers={"Authorization": f"Token {token}", "Accept": ACCEPT},
            max_bytes=max_bytes,
        )
    except OutboundError as exc:
        raise PaperlessError(exc.code.value) from None
    if response.status_code in {401, 403, 404, 406}:
        raise PaperlessError(
            {
                401: PaperlessErrorCode.TOKEN_REJECTED,
                403: PaperlessErrorCode.PERMISSION_DENIED,
                404: PaperlessErrorCode.NOT_FOUND,
                406: PaperlessErrorCode.UNSUPPORTED_VERSION,
            }[response.status_code]
        )
    if response.status_code != 200:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
    return response.body
