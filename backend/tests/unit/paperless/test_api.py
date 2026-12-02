"""Token check against the Paperless-ngx profile endpoint (#26)."""

import json
from collections.abc import Sequence

import httpx2
import pytest

from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.paperless.api import (
    ACCEPT,
    PaperlessError,
    api_url,
    check_token,
    parse_version,
)


async def _resolve(host: str, port: int) -> Sequence[str]:
    return ["172.18.0.5"]


def _client(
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


def _profile(
    username: object = "alice", version: str | None = "3.5.1", status: int = 200
) -> httpx2.Response:
    headers = {"X-Version": version} if version is not None else {}
    return httpx2.Response(
        status,
        headers=headers,
        content=json.dumps({"user": {"id": 2, "username": username}, "settings": {}}),
    )


async def test_valid_token() -> None:
    requests: list[httpx2.Request] = []
    result = await check_token(_client(_profile(), requests), "http://paperless:8000/base", "t0k")
    assert (result.username, result.version) == ("alice", "3.5.1")
    assert requests[0].url.path == "/base/api/ui_settings/"
    assert requests[0].headers["authorization"] == "Token t0k"
    assert requests[0].headers["accept"] == ACCEPT


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (_profile(status=401), "token_rejected"),
        (_profile(status=403), "token_rejected"),
        (_profile(status=406), "unsupported_version"),
        (_profile(version="2.20.3"), "unsupported_version"),
        (_profile(status=500), "invalid_response"),
        (_profile(status=404), "invalid_response"),
        (_profile(version=None), "invalid_response"),
        (_profile(version="banana"), "invalid_response"),
        (_profile(username=None), "invalid_response"),
        (_profile(username="\x00\x01"), "invalid_response"),
        (
            httpx2.Response(200, headers={"X-Version": "3.0.0"}, content=b"<html>"),
            "invalid_response",
        ),
        (httpx2.Response(200, headers={"X-Version": "3.0.0"}, content=b"[]"), "invalid_response"),
        (
            httpx2.Response(200, headers={"X-Version": "3.0.0"}, content=b'{"user": "x"}'),
            "invalid_response",
        ),
    ],
)
async def test_failures(response: httpx2.Response, code: str) -> None:
    with pytest.raises(PaperlessError) as caught:
        await check_token(_client(response), "http://paperless", "t")
    assert caught.value.code == code


async def test_blocked_target() -> None:
    client = OutboundClient(allowlist=Allowlist(), timeout_seconds=5, resolver=_resolve)
    with pytest.raises(PaperlessError) as caught:
        await check_token(client, "http://paperless", "t")
    assert caught.value.code == "target_blocked"


async def test_username_is_cleaned() -> None:
    result = await check_token(
        _client(_profile(username=" bob​\n" + "x" * 300)), "http://paperless", "t"
    )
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
