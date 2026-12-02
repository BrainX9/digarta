"""Metadata cache per Paperless-ngx connection (#27, FR-40) against PostgreSQL."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.core.config import Settings, get_settings
from digarta.core.crypto import read_key_file
from digarta.jobs.worker import run_workers
from digarta.outbound.client import OutboundClient
from digarta.paperless import cache, tasks
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_paperless_api import (
    ADMIN,
    TOKEN,
    USER,
    FakePaperless,
    _make_client,
    _resolve,
)

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
OTHER_TOKEN = "b" * 40  # synthetic placeholder


class MetadataPaperless(FakePaperless):
    """Lists depend on the token, as Paperless-ngx filters them by object permissions."""

    def __init__(self) -> None:
        super().__init__()
        self.valid_tokens = {TOKEN: "alice", OTHER_TOKEN: "bob"}
        self.lists: dict[str, dict[str, list[dict[str, object]]]] = {
            TOKEN: {
                "correspondents": [{"id": 1, "name": "ACME"}, {"id": 2, "name": "Bank"}],
                "document_types": [{"id": 3, "name": "Invoice"}],
                "tags": [{"id": 4, "name": "Inbox", "color": "#a6cee3", "is_inbox_tag": True}],
                "custom_fields": [
                    {
                        "id": 5,
                        "name": "Status",
                        "data_type": "select",
                        "extra_data": {"select_options": [{"id": "o1", "label": "Open"}]},
                    }
                ],
            },
            OTHER_TOKEN: {
                "correspondents": [{"id": 2, "name": "Bank"}],
                "document_types": [],
                "tags": [],
                "custom_fields": [],
            },
        }
        self.list_status = 200
        self.denied: set[str] = set()  # lists the token's user may not read (403)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        name = request.url.path.removeprefix("/api/").strip("/")
        if name in {"profile", "ui_settings"}:
            return super().__call__(request)
        self.requests.append(request)
        token = request.headers.get("authorization", "").removeprefix("Token ")
        if name in self.denied:
            return httpx2.Response(403)
        if self.list_status != 200 or token not in self.lists:
            return httpx2.Response(self.list_status if self.list_status != 200 else 401)
        results = self.lists[token][name]
        return httpx2.Response(
            200,
            headers={"X-Version": "3.5.1"},
            content=json.dumps({"count": len(results), "next": None, "results": results}),
        )


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


@pytest.fixture
def paperless() -> MetadataPaperless:
    return MetadataPaperless()


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime.now(UTC))  # the worker uses the wall clock


@pytest.fixture
def settings(database_url: str, key_file: Path) -> Settings:
    return Settings(
        database_url=database_url,
        secret_key_file=key_file,
        outbound_allowed_private=("paperless",),
        paperless_check_rate_limit=6,
    )


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    from digarta.core.crypto import generate_key

    path = tmp_path / "digarta.key"
    path.write_text(generate_key())
    return path


@pytest.fixture
def web(settings: Settings, clock: Clock, paperless: MetadataPaperless) -> Iterator[TestClient]:
    with _make_client(settings, clock, paperless) as client:
        yield client


@pytest.fixture
def admin_web(
    settings: Settings, clock: Clock, paperless: MetadataPaperless
) -> Iterator[TestClient]:
    with _make_client(settings, clock, paperless) as client:
        yield client


@pytest.fixture(autouse=True)
def _worker_network(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    paperless: MetadataPaperless,
    key_file: Path,
) -> None:
    """The worker reaches the fake Paperless-ngx with the test key."""
    monkeypatch.setattr(
        tasks,
        "outbound_client",
        lambda _settings: OutboundClient(
            allowlist=settings.outbound_allowlist,
            timeout_seconds=5,
            resolver=_resolve,
            transport=httpx2.MockTransport(paperless),
        ),
    )
    monkeypatch.setattr(tasks, "secret_box", lambda _settings: read_key_file(key_file))


async def _drain() -> None:
    await run_workers(get_settings(), wait=False)


async def _connected(
    admin_web: TestClient, web: TestClient, factory: Factory, token: str = TOKEN
) -> str:
    await _signed_in(admin_web, factory, role=Role.ADMIN)
    instance = admin_web.post(
        ADMIN, json={"name": "Home", "base_url": "http://paperless:8000"}, headers=_csrf(admin_web)
    ).json()
    if not web.cookies:
        await _signed_in(web, factory)
    response = web.put(
        f"{USER}/{instance['id']}/connection", json={"token": token}, headers=_csrf(web)
    )
    assert response.status_code == 200, response.text
    instance_id: str = instance["id"]
    return instance_id


def _status(web: TestClient) -> dict[str, Any]:
    status: dict[str, Any] = web.get(USER).json()["instances"][0]["connection"]["metadata"]
    return status


async def test_saving_a_token_fills_the_cache(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    pending = _status(web)
    assert (pending["refreshing"], pending["refreshed_at"]) == (True, None)
    await _drain()

    status = _status(web)
    assert status["refreshing"] is False
    assert status["error"] is None
    assert status["refreshed_at"] is not None
    assert status["counts"] == {
        "correspondents": 2,
        "document_types": 1,
        "tags": 1,
        "custom_fields": 1,
    }
    data = web.get(f"{USER}/{instance_id}/metadata").json()
    assert data["correspondents"] == [{"id": 1, "name": "ACME"}, {"id": 2, "name": "Bank"}]
    assert data["document_types"] == [{"id": 3, "name": "Invoice"}]
    assert data["tags"] == [
        {"id": 4, "name": "Inbox", "color": "#a6cee3", "is_inbox_tag": True, "parent": None}
    ]
    assert data["custom_fields"] == [
        {
            "id": 5,
            "name": "Status",
            "data_type": "select",
            "select_options": [{"id": "o1", "label": "Open"}],
        }
    ]
    assert data["status"]["counts"]["correspondents"] == 2


async def test_new_token_empties_the_cache_and_respects_permissions(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    await _drain()
    assert _status(web)["counts"]["correspondents"] == 2

    response = web.put(
        f"{USER}/{instance_id}/connection", json={"token": OTHER_TOKEN}, headers=_csrf(web)
    )
    assert response.json()["paperless_username"] == "bob"
    emptied = response.json()["metadata"]
    assert emptied["counts"]["correspondents"] == 0
    assert (emptied["refreshing"], emptied["refreshed_at"]) == (True, None)
    await _drain()
    assert web.get(f"{USER}/{instance_id}/metadata").json()["correspondents"] == [
        {"id": 2, "name": "Bank"}
    ]


async def test_new_url_empties_the_caches_of_all_connections(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    await _drain()
    admin_web.patch(
        f"{ADMIN}/{instance_id}",
        json={"base_url": "http://paperless:9000"},
        headers=_csrf(admin_web),
    )
    status = _status(web)
    assert status["counts"] == {
        "correspondents": 0,
        "document_types": 0,
        "tags": 0,
        "custom_fields": 0,
    }
    assert status["refreshed_at"] is None


async def test_failed_refresh_keeps_the_previous_cache(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    paperless: MetadataPaperless,
    clock: Clock,
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    await _drain()
    refreshed = _status(web)["refreshed_at"]
    paperless.list_status = 401  # token revoked in Paperless-ngx
    clock.now += timedelta(seconds=1)
    response = web.post(f"{USER}/{instance_id}/metadata/refresh", headers=_csrf(web))
    assert response.status_code == 202
    assert response.json()["metadata"]["refreshing"] is True
    await _drain()
    status = _status(web)
    assert (status["error"], status["refreshed_at"], status["refreshing"]) == (
        "token_rejected",
        refreshed,
        False,
    )
    assert status["counts"]["correspondents"] == 2


async def test_refresh_is_not_queued_twice(
    admin_web: TestClient, web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    for _ in range(2):
        assert (
            web.post(f"{USER}/{instance_id}/metadata/refresh", headers=_csrf(web)).status_code
            == 202
        )
    async with engine.connect() as connection:
        jobs = await connection.scalar(
            text(
                "SELECT count(*) FROM procrastinate_jobs "
                "WHERE task_name = 'refresh_paperless_metadata' AND status = 'todo'"
            )
        )
    assert jobs == 1


async def test_refresh_errors(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    settings: Settings,
    clock: Clock,
    paperless: MetadataPaperless,
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    url = f"{USER}/{instance_id}/metadata/refresh"
    assert web.post(url).status_code == 403  # CSRF
    key = _create(web)["key"]
    assert (
        web.get(
            f"{USER}/{instance_id}/metadata", headers={"Authorization": f"Bearer {key}"}
        ).status_code
        == 401
    )
    missing = f"{USER}/{uuid.uuid4()}/metadata"
    assert web.get(missing).status_code == 404
    assert web.post(f"{missing}/refresh", headers=_csrf(web)).status_code == 404
    for _ in range(4):  # 1 check when saving + 1 refresh above + 4 = the limit of 6
        web.post(url, headers=_csrf(web))
    throttled = web.post(url, headers=_csrf(web))
    assert throttled.status_code == 429
    no_key = Settings(database_url=settings.database_url, outbound_allowed_private=("paperless",))
    with _make_client(no_key, clock, paperless) as other:
        await _signed_in(other, session_factory)
        assert other.post(url, headers=_csrf(other)).status_code == 503


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_caches_are_private(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    settings: Settings,
    clock: Clock,
    paperless: MetadataPaperless,
    role: Role,
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    await _drain()
    with _make_client(settings, clock, paperless) as other:
        await _signed_in(other, session_factory, role=role)
        assert other.get(f"{USER}/{instance_id}/metadata").status_code == 404
        assert (
            other.post(f"{USER}/{instance_id}/metadata/refresh", headers=_csrf(other)).status_code
            == 404
        )


async def test_periodic_refresh_selects_stale_caches(
    admin_web: TestClient, web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    await _connected(admin_web, web, session_factory)
    await _drain()
    now = datetime.now(UTC)
    max_age = timedelta(hours=6)
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        connection_id = connection.id

    async def stale(refreshed: datetime | None, error: str | None) -> int:
        async with session_factory() as db:
            await db.execute(
                update(PaperlessConnection)
                .where(PaperlessConnection.id == connection_id)
                .values(metadata_refreshed_at=refreshed, metadata_error=error)
            )
            await db.commit()
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM procrastinate_jobs"))
        return await cache.request_stale_refreshes(session_factory, now=now, max_age=max_age)

    assert await stale(now - timedelta(hours=1), None) == 0  # fresh
    assert await stale(now - timedelta(hours=7), None) == 1  # old
    assert await stale(None, "unreachable") == 1  # never filled, server was down
    assert await stale(None, "token_rejected") == 0  # needs a new token first
    assert await stale(None, "token_unreadable") == 0


async def test_periodic_job_runs_in_the_worker(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    from typing import cast

    from procrastinate.job_context import JobContext

    await _connected(admin_web, web, session_factory)
    await _drain()
    async with session_factory() as db:
        await db.execute(update(PaperlessConnection).values(metadata_refreshed_at=None))
        await db.commit()
    context = cast(
        JobContext,
        type("C", (), {"additional_context": {"session_factory": session_factory}})(),
    )
    await tasks.refresh_stale_paperless_metadata.func(context, timestamp=0)
    await _drain()
    assert _status(web)["refreshed_at"] is not None


async def test_stale_results_are_discarded(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    settings: Settings,
    paperless: MetadataPaperless,
    engine: AsyncEngine,
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    async with engine.begin() as raw:
        await raw.execute(text("DELETE FROM procrastinate_jobs"))
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        connection_id = connection.id
    box = read_key_file(settings.secret_key_file)  # type: ignore[arg-type]

    class TokenChangesDuringFetch(OutboundClient):
        async def request(self, *args: Any, **kwargs: Any) -> Any:
            async with session_factory() as db:
                await db.execute(
                    update(PaperlessConnection).values(token_ciphertext=b"changed-meanwhile")
                )
                await db.commit()
            return await super().request(*args, **kwargs)

    client = TokenChangesDuringFetch(
        allowlist=settings.outbound_allowlist,
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(paperless),
    )
    await cache.refresh(session_factory, connection_id, box=box, client=client)
    async with session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(PaperlessMetadata)) == 0
    assert web.get(f"{USER}/{instance_id}/metadata").json()["status"]["refreshed_at"] is None


async def test_refresh_without_key_or_with_unreadable_token(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    settings: Settings,
    paperless: MetadataPaperless,
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        connection_id = connection.id
    client = OutboundClient(
        allowlist=settings.outbound_allowlist,
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(paperless),
    )
    await cache.refresh(session_factory, connection_id, box=None, client=client)
    assert _status(web)["error"] == "encryption_unavailable"
    async with session_factory() as db:
        await db.execute(update(PaperlessConnection).values(key_id="00000000"))
        await db.commit()
    box = read_key_file(settings.secret_key_file)  # type: ignore[arg-type]
    await cache.refresh(session_factory, connection_id, box=box, client=client)
    assert _status(web)["error"] == "token_unreadable"
    await cache.refresh(session_factory, uuid.uuid4(), box=box, client=client)  # gone: no-op
    assert web.get(f"{USER}/{instance_id}/metadata").status_code == 200


async def test_unexpected_errors_end_the_refresh(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _connected(admin_web, web, session_factory)
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        connection_id = connection.id

    async def boom(*_: Any) -> None:
        raise RuntimeError("bug")

    monkeypatch.setattr(cache, "fetch_all", boom)
    box = read_key_file(settings.secret_key_file)  # type: ignore[arg-type]
    client = OutboundClient(allowlist=settings.outbound_allowlist, timeout_seconds=5)
    await cache.refresh(session_factory, connection_id, box=box, client=client)
    status = _status(web)
    assert (status["error"], status["refreshing"]) == ("refresh_failed", False)


async def test_connection_removed_during_refresh(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance_id = await _connected(admin_web, web, session_factory)
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        connection_id = connection.id

    async def remove_then_fetch(*_: Any) -> Any:
        from digarta.paperless.metadata import FetchResult

        web.delete(f"{USER}/{instance_id}/connection", headers=_csrf(web))
        return FetchResult(skipped=2, truncated=True)

    monkeypatch.setattr(cache, "fetch_all", remove_then_fetch)
    box = read_key_file(settings.secret_key_file)  # type: ignore[arg-type]
    client = OutboundClient(allowlist=settings.outbound_allowlist, timeout_seconds=5)
    await cache.refresh(session_factory, connection_id, box=box, client=client)
    async with session_factory() as db:
        assert await db.get(PaperlessConnection, connection_id) is None


async def test_new_url_without_connections(admin_web: TestClient, session_factory: Factory) -> None:
    await _signed_in(admin_web, session_factory, role=Role.ADMIN)
    instance = admin_web.post(
        ADMIN, json={"name": "Empty", "base_url": "http://paperless:8000"}, headers=_csrf(admin_web)
    ).json()
    moved = admin_web.patch(
        f"{ADMIN}/{instance['id']}",
        json={"base_url": "http://paperless:9000"},
        headers=_csrf(admin_web),
    )
    assert moved.json()["base_url"] == "http://paperless:9000"


async def test_lists_the_user_may_not_read_stay_empty(
    admin_web: TestClient, web: TestClient, session_factory: Factory, paperless: MetadataPaperless
) -> None:
    paperless.denied = {"custom_fields"}
    await _connected(admin_web, web, session_factory)
    await _drain()
    status = _status(web)
    assert status["error"] is None
    assert status["counts"] == {
        "correspondents": 2,
        "document_types": 1,
        "tags": 1,
        "custom_fields": 0,
    }
