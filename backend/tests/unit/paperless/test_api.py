"""Token check against Paperless-ngx (#26, #27): validity from /api/profile/, name if allowed."""

import json
from collections.abc import Sequence

import httpx2
import pytest

from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.paperless.api import (
    ACCEPT,
    MAX_IMAGE_BYTES,
    PaperlessError,
    api_url,
    check_token,
    current_user_id,
    get_image,
    image_type,
    parse_version,
)


async def _resolve(host: str, port: int) -> Sequence[str]:
    return ["172.18.0.5"]


def _client(
    profile: httpx2.Response,
    ui_settings: httpx2.Response | None = None,
    requests: list[httpx2.Request] | None = None,
) -> OutboundClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if requests is not None:
            requests.append(request)
        if request.url.path.endswith("/profile/"):
            return profile
        return ui_settings if ui_settings is not None else _settings()

    return OutboundClient(
        allowlist=Allowlist.parse(["paperless"]),
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(handler),
    )


def _profile(version: str | None = "3.5.1", status: int = 200) -> httpx2.Response:
    headers = {"X-Version": version} if version is not None else {}
    # Paperless-ngx repeats the token in the profile; DIGARTA must not use the body.
    return httpx2.Response(
        status, headers=headers, content=json.dumps({"email": "x", "auth_token": "t0k"})
    )


def _settings(username: object = "alice", status: int = 200) -> httpx2.Response:
    return httpx2.Response(
        status,
        headers={"X-Version": "3.5.1"},
        content=json.dumps({"user": {"id": 2, "username": username}, "settings": {}}),
    )


async def test_valid_token() -> None:
    requests: list[httpx2.Request] = []
    result = await check_token(
        _client(_profile(), requests=requests), "http://paperless:8000/base", "t0k"
    )
    assert (result.username, result.version) == ("alice", "3.5.1")
    assert [r.url.path for r in requests] == ["/base/api/profile/", "/base/api/ui_settings/"]
    assert {r.headers["authorization"] for r in requests} == {"Token t0k"}
    assert {r.headers["accept"] for r in requests} == {ACCEPT}


@pytest.mark.parametrize(
    "ui_settings",
    [
        _settings(status=403),  # no "view UI settings" permission
        _settings(username=None),
        _settings(username="\x00\x01"),
        httpx2.Response(200, headers={"X-Version": "3.0.0"}, content=b"[]"),
        httpx2.Response(200, headers={"X-Version": "3.0.0"}, content=b'{"user": "x"}'),
    ],
)
async def test_user_name_is_optional(ui_settings: httpx2.Response) -> None:
    result = await check_token(_client(_profile(), ui_settings), "http://paperless", "t")
    assert (result.username, result.version) == (None, "3.5.1")


@pytest.mark.parametrize(
    ("profile", "ui_settings", "code"),
    [
        (_profile(status=401), None, "token_rejected"),
        (_profile(status=403), None, "token_rejected"),
        (_profile(status=406), None, "unsupported_version"),
        (_profile(version="2.20.3"), None, "unsupported_version"),
        (_profile(status=500), None, "invalid_response"),
        (_profile(status=404), None, "invalid_response"),
        (_profile(version=None), None, "invalid_response"),
        (_profile(version="banana"), None, "invalid_response"),
        (
            httpx2.Response(200, headers={"X-Version": "3.0.0"}, content=b"<html>"),
            None,
            "invalid_response",
        ),
        (_profile(), _settings(status=401), "token_rejected"),
        (_profile(), _settings(status=500), "invalid_response"),
    ],
)
async def test_failures(
    profile: httpx2.Response, ui_settings: httpx2.Response | None, code: str
) -> None:
    with pytest.raises(PaperlessError) as caught:
        await check_token(_client(profile, ui_settings), "http://paperless", "t")
    assert caught.value.code == code


async def test_blocked_target() -> None:
    client = OutboundClient(allowlist=Allowlist(), timeout_seconds=5, resolver=_resolve)
    with pytest.raises(PaperlessError) as caught:
        await check_token(client, "http://paperless", "t")
    assert caught.value.code == "target_blocked"


async def test_username_is_cleaned() -> None:
    result = await check_token(
        _client(_profile(), _settings(username=" bob\u200b\n" + "x" * 300)),
        "http://paperless",
        "t",
    )
    assert result.username is not None
    assert result.username.startswith("bob")
    assert "\n" not in result.username
    assert len(result.username) == 150


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("3.5.1", (3, 5)),
        ("v3.0", (3, 0)),
        ("3.6.0-beta.rc1", (3, 6)),
        ("10.2.3", (10, 2)),
        ("", None),
        ("3", None),
        ("3.5.1; rm -rf", None),
    ],
)
def test_parse_version(value: str, expected: tuple[int, int] | None) -> None:
    assert parse_version(value) == expected


def test_api_url() -> None:
    assert api_url("http://p:8000/", "profile/") == "http://p:8000/api/profile/"
    assert api_url("http://p/sub", "/tasks/") == "http://p/sub/api/tasks/"


async def test_send_json_maps_every_answer() -> None:
    import httpx2

    from digarta.outbound.client import OutboundClient
    from digarta.outbound.policy import Allowlist
    from digarta.paperless.api import PaperlessError, send_json

    async def resolve(host: str, port: int) -> list[str]:
        return ["172.18.0.5"]

    def client(response: httpx2.Response | Exception) -> OutboundClient:
        def handler(request: httpx2.Request) -> httpx2.Response:
            if isinstance(response, Exception):
                raise response
            return response

        return OutboundClient(
            Allowlist.parse(["paperless"]),
            5,
            resolver=resolve,
            transport=httpx2.MockTransport(handler),
        )

    ok = client(httpx2.Response(201, content=b'{"id": 1}'))
    assert await send_json(ok, "http://paperless", "POST", "custom_fields/", "t", {}) == {"id": 1}
    for response, code in (
        (httpx2.Response(400, content=b'{"name": ["secret detail"]}'), "rejected"),
        (httpx2.Response(401), "token_rejected"),
        (httpx2.Response(403), "permission_denied"),
        (httpx2.Response(406), "unsupported_version"),
        (httpx2.Response(500), "invalid_response"),
        (httpx2.Response(200, content=b"not json"), "invalid_response"),
        (httpx2.ConnectError("refused"), "unreachable"),
    ):
        with pytest.raises(PaperlessError) as caught:
            await send_json(client(response), "http://paperless", "PATCH", "documents/1/", "t", {})
        assert caught.value.code == code


# --- Thumbnails (0.6.5) -----------------------------------------------------------------------


def _image_client(
    response: httpx2.Response, requests: list[httpx2.Request] | None = None
) -> OutboundClient:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if requests is not None:
            requests.append(request)
        return response

    return OutboundClient(
        allowlist=Allowlist.parse(["paperless"]),
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(handler),
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"\x89PNG\r\n\x1a\n...", "image/png"),
        (b"\xff\xd8\xff\xe0...", "image/jpeg"),
        (b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        (b"RIFF\x00\x00\x00\x00WAVEfmt ", None),
        (b"<svg onload=alert(1)>", None),
        (b"GIF89a", None),
        (b"", None),
    ],
)
def test_image_type_judges_the_content(body: bytes, expected: str | None) -> None:
    assert image_type(body) == expected


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "token_rejected"),
        (403, "permission_denied"),
        (404, "not_found"),
        (406, "unsupported_version"),
        (500, "invalid_response"),
    ],
)
async def test_get_image_errors(status: int, code: str) -> None:
    client = _image_client(httpx2.Response(status, content=b"x"))
    with pytest.raises(PaperlessError) as error:
        await get_image(client, "http://paperless:8000", "documents/1/thumb/", "t0k")
    assert error.value.code == code


async def test_get_image_limits_the_size() -> None:
    client = _image_client(
        httpx2.Response(200, content=b"\x89PNG\r\n\x1a\n" + b"0" * MAX_IMAGE_BYTES)
    )
    with pytest.raises(PaperlessError) as error:
        await get_image(client, "http://paperless:8000", "documents/1/thumb/", "t0k")
    assert error.value.code == "invalid_response"


async def test_get_image_sends_the_token() -> None:
    requests: list[httpx2.Request] = []
    client = _image_client(httpx2.Response(200, content=b"\x89PNG\r\n\x1a\n"), requests=requests)
    body = await get_image(client, "http://paperless:8000", "documents/7/thumb/", "t0k")
    assert body.startswith(b"\x89PNG")
    assert requests[0].url.path == "/api/documents/7/thumb/"
    assert requests[0].headers["authorization"] == "Token t0k"


# --- Own Paperless-ngx user for deleting notes (0.6.5) -----------------------------------------


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (_settings(), 2),
        (httpx2.Response(403), None),
        (httpx2.Response(200, content=json.dumps({"user": {"id": True}})), None),
        (httpx2.Response(200, content=json.dumps(["x"])), None),
    ],
)
async def test_current_user_id(response: httpx2.Response, expected: int | None) -> None:
    client = _image_client(response)
    assert await current_user_id(client, "http://paperless:8000", "t0k") == expected


async def test_current_user_id_passes_other_errors_on() -> None:
    with pytest.raises(PaperlessError) as error:
        await current_user_id(_image_client(httpx2.Response(401)), "http://paperless:8000", "t")
    assert error.value.code == "token_rejected"
