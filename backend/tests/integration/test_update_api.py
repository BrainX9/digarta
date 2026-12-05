"""GET /api/v1/admin/update: admins only, switchable, never fails (0.3.0)."""

from collections.abc import Iterator
from datetime import UTC, datetime

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta import __version__, updates
from digarta.api.v1.meta import get_update_client
from digarta.core.config import Settings
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import Clock
from tests.integration.test_upload_api import _client
from tests.unit.test_updates import GitHub, _resolve

pytestmark = pytest.mark.integration

URL = "/api/v1/admin/update"


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    updates.reset()
    yield
    updates.reset()


def _web(settings: Settings, github: GitHub) -> TestClient:
    client = _client(settings, Clock(datetime.now(UTC)))
    client.app.dependency_overrides[get_update_client] = lambda: OutboundClient(  # type: ignore[attr-defined]
        allowlist=Allowlist.parse(()),
        timeout_seconds=1,
        resolver=_resolve,
        transport=httpx2.MockTransport(github),
    )
    return client


async def test_update_status(
    database_url: str, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    github = GitHub()
    github.response = httpx2.Response(200, content=b'{"tag_name": "v99.0.0"}')
    with _web(Settings(database_url=database_url), github) as web:
        await _signed_in(web, session_factory)
        assert web.get(URL).status_code == 403
        assert github.requests == []
    with _web(Settings(database_url=database_url), github) as admin:
        await _signed_in(admin, session_factory, role=Role.ADMIN)
        status = admin.get(URL).json()
        assert status["enabled"] is True
        assert (status["current"], status["latest"], status["update_available"]) == (
            __version__,
            "99.0.0",
            True,
        )
        assert status["release_url"].endswith("/releases/tag/v99.0.0")
    with _web(Settings(database_url=database_url, update_check=False), github) as off:
        await _signed_in(off, session_factory, role=Role.ADMIN)
        assert off.get(URL).json()["enabled"] is False
    assert len(github.requests) == 1


def test_update_client_uses_a_short_timeout(database_url: str) -> None:
    client = get_update_client(Settings(database_url=database_url))
    assert client.timeout_seconds == updates.TIMEOUT_SECONDS
