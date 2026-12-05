"""Update hint for admins: version comparison, caching, failures (0.3.0)."""

import json
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta

import httpx2
import pytest

from digarta import updates
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=UTC)


async def _resolve(host: str, port: int) -> Sequence[str]:
    return ["140.82.121.6"] if host == "api.github.com" else []


class GitHub:
    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.response = httpx2.Response(200, content=json.dumps({"tag_name": "v0.4.1"}))

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return self.response


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    updates.reset()
    yield
    updates.reset()


def _client(github: GitHub) -> OutboundClient:
    return OutboundClient(
        allowlist=Allowlist.parse(()),
        timeout_seconds=updates.TIMEOUT_SECONDS,
        resolver=_resolve,
        transport=httpx2.MockTransport(github),
    )


def test_versions() -> None:
    assert updates.parse("v0.3.0") == (0, 3, 0)
    assert updates.parse("0.10.2") == (0, 10, 2)
    assert updates.parse("0.4.0-rc.1") is None
    assert updates.is_newer("0.10.0", "0.9.9")
    assert not updates.is_newer("0.3.0", "0.3.0")
    assert not updates.is_newer("0.2.9", "0.3.0")
    assert not updates.is_newer("0.4.0", "dev")


async def test_newer_release_is_reported_and_cached() -> None:
    github = GitHub()
    info = await updates.check(_client(github), now=NOW, current="0.3.0")
    assert (info.latest, info.update_available, info.checked_at) == ("0.4.1", True, NOW)
    assert info.release_url == "https://github.com/BrainX9/digarta/releases/tag/v0.4.1"
    [request] = github.requests
    assert request.url.path == "/repos/BrainX9/digarta/releases/latest"
    assert request.headers["Host"] == "api.github.com"  # pinned IP, original host
    assert request.headers["User-Agent"] == "DIGARTA-update-check"
    assert request.content == b""  # nothing about the installation is sent

    await updates.check(_client(github), now=NOW + timedelta(hours=23), current="0.3.0")
    assert len(github.requests) == 1  # cached for a day
    same = await updates.check(_client(github), now=NOW + timedelta(hours=25), current="0.4.1")
    assert len(github.requests) == 2
    assert (same.update_available, same.release_url) == (False, None)


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(403),
        httpx2.Response(200, content=b"not json"),
        httpx2.Response(200, content=b"[]"),
        httpx2.Response(200, content=json.dumps({"tag_name": "v1.0.0-rc.1"})),
        httpx2.Response(200, content=json.dumps({"tag_name": 5})),
    ],
)
async def test_failures_show_nothing_and_retry_later(response: httpx2.Response) -> None:
    github = GitHub()
    github.response = response
    info = await updates.check(_client(github), now=NOW, current="0.3.0")
    assert (info.latest, info.update_available, info.checked_at) == (None, False, None)
    await updates.check(_client(github), now=NOW + timedelta(minutes=59), current="0.3.0")
    assert len(github.requests) == 1
    await updates.check(_client(github), now=NOW + timedelta(hours=1), current="0.3.0")
    assert len(github.requests) == 2


async def test_unreachable_github_does_not_fail() -> None:
    def offline(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("offline", request=request)

    client = OutboundClient(
        allowlist=Allowlist.parse(()),
        timeout_seconds=1,
        resolver=_resolve,
        transport=httpx2.MockTransport(offline),
    )
    info = await updates.check(client, now=NOW, current="0.3.0")
    assert info.update_available is False
