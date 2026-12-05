"""Invoice cache, sync and list (FR-58, ADR-0013) against PostgreSQL and a fake Paperless-ngx."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.api.v1.paperless import get_outbound_client
from digarta.core.config import Settings
from digarta.core.crypto import generate_key, read_key_file
from digarta.core.deps import get_now
from digarta.invoices import sync, tasks
from digarta.invoices.models import InvoiceSettings, InvoiceSync
from digarta.main import create_app
from digarta.outbound.client import OutboundClient
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_document_processing import _context
from tests.integration.test_paperless_api import ADMIN, TOKEN, USER, _resolve

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)


def _doc(i: int, **extra: Any) -> dict[str, Any]:
    return {
        "id": i,
        "title": f"Rechnung {i}",
        "correspondent": 1,
        "document_type": 2,
        "created": "2026-11-30",
        "modified": "2026-12-01T10:00:00.123456Z",
        "custom_fields": [
            {"field": 7, "value": i % 2 == 0},
            {"field": 8, "value": "o1"},
            {"field": 9, "value": "EUR12.50"},
            {"field": 10, "value": None},
        ],
        **extra,
    }


class Paperless:
    """Profile check and GET /api/documents/ with 25 per page (like a real instance)."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.documents: list[Any] = [_doc(i) for i in range(1, 31)]
        self.status = 200

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.url.path == "/api/documents/":
            if self.status != 200:
                return httpx2.Response(self.status)
            page = int(request.url.params["page"])
            chunk = self.documents[(page - 1) * 25 : page * 25]
            return httpx2.Response(
                200,
                content=json.dumps(
                    {"count": len(self.documents), "results": chunk, "next": "http://evil/"}
                ),
            )
        return httpx2.Response(
            200,
            headers={"X-Version": "3.5.1"},
            content=json.dumps({"user": {"id": 2, "username": "alice"}, "settings": {}}),
        )


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


@pytest.fixture
def paperless() -> Paperless:
    return Paperless()


@pytest.fixture
def key(tmp_path: Path) -> Path:
    path = tmp_path / "digarta.key"
    path.write_text(generate_key())
    return path


@pytest.fixture
def settings(database_url: str, key: Path) -> Settings:
    return Settings(
        database_url=database_url, secret_key_file=key, outbound_allowed_private=("paperless",)
    )


def _outbound(settings: Settings, paperless: Paperless) -> OutboundClient:
    return OutboundClient(
        allowlist=settings.outbound_allowlist,
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(paperless),
    )


def _client(settings: Settings, paperless: Paperless) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: NOW
    app.dependency_overrides[get_outbound_client] = lambda: _outbound(settings, paperless)
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def web(settings: Settings, paperless: Paperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _setup(
    web: TestClient,
    settings: Settings,
    paperless: Paperless,
    factory: Factory,
    *,
    only_open: bool = False,
) -> str:
    with _client(settings, paperless) as admin:
        await _signed_in(admin, factory, role=Role.ADMIN)
        instance_id = admin.post(
            ADMIN, json={"name": "Heim", "base_url": "http://paperless:8000"}, headers=_csrf(admin)
        ).json()["id"]
    await _signed_in(web, factory)
    assert web.put(
        f"{USER}/{instance_id}/connection", json={"token": TOKEN}, headers=_csrf(web)
    ).status_code in (200, 201)
    async with factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        db.add_all(
            PaperlessMetadata(
                connection_id=connection.id, kind=kind, paperless_id=pid, name=name, details=details
            )
            for kind, pid, name, details in [
                ("correspondent", 1, "Musterbank AG", {}),
                ("document_type", 2, "Rechnung", {}),
                (
                    "custom_field",
                    8,
                    "Zahlungsart",
                    {"data_type": "select", "select_options": [{"id": "o1", "label": "Bar"}]},
                ),
            ]
        )
        db.add(
            InvoiceSettings(
                instance_id=uuid.UUID(instance_id),
                document_type_ids=[2],
                only_open=only_open,
                paid_field_id=7,
                payment_method_field_id=8,
                amount_field_id=9,
                paid_on_field_id=10,
            )
        )
        await db.commit()
    return str(instance_id)


def _box(settings: Settings) -> Any:
    assert settings.secret_key_file is not None
    return read_key_file(settings.secret_key_file)


async def _run(factory: Factory, settings: Settings, paperless: Paperless) -> None:
    async with factory() as db:
        ids = [c.id for c in await db.scalars(select(PaperlessConnection))]
    for connection_id in ids:
        await sync.sync(
            factory,
            connection_id,
            box=_box(settings),
            client=_outbound(settings, paperless),
        )


async def test_sync_and_list(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _setup(web, settings, paperless, session_factory)
    started = web.post("/api/v1/invoices/sync", headers=_csrf(web))
    assert started.status_code == 202
    assert [(s["instance_name"], s["syncing"]) for s in started.json()] == [("Heim", True)]
    await _run(session_factory, settings, paperless)

    listing = web.get("/api/v1/invoices").json()
    assert listing["total"] == 30  # all pages, although the server sends 25 per page
    assert (len(listing["items"]), listing["page"], listing["page_size"]) == (25, 1, 25)
    assert listing["syncs"][0]["syncing"] is False
    assert listing["syncs"][0]["synced_at"] is not None
    first = listing["items"][0]
    assert first["correspondent"] == {"id": 1, "name": "Musterbank AG"}
    assert first["document_type"] == {"id": 2, "name": "Rechnung"}
    assert (first["amount"], first["payment_method"], first["paid_on"]) == ("EUR12.50", "Bar", None)
    assert first["paperless_url"].startswith("http://paperless:8000/documents/")
    params = paperless.requests[-1].url.params
    assert params["document_type__id__in"] == "2"
    assert "custom_field_query" not in params
    assert {r.url.host for r in paperless.requests} == {"172.18.0.5"}  # no next links followed

    assert web.get("/api/v1/invoices?paid=open").json()["total"] == 15
    assert all(i["paid"] for i in web.get("/api/v1/invoices?paid=paid").json()["items"])
    assert web.get("/api/v1/invoices?correspondent=99").json()["items"] == []
    assert web.get("/api/v1/invoices?document_type=2").json()["total"] == 30
    assert web.get(f"/api/v1/invoices?instance={uuid.uuid4()}").json()["items"] == []
    assert web.get(f"/api/v1/invoices?instance={instance_id}").json()["total"] == 30


async def test_only_open_and_errors(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    await _setup(web, settings, paperless, session_factory, only_open=True)
    paperless.documents = [
        _doc(1),
        {"id": "x"},
        _doc(1),
        _doc(2, custom_fields="bad", created="nope", modified="nope"),
    ]
    await _run(session_factory, settings, paperless)
    query = json.loads(paperless.requests[-1].url.params["custom_field_query"])
    assert query == ["OR", [[7, "exact", False], [7, "exists", False], [7, "isnull", True]]]
    items = web.get("/api/v1/invoices").json()["items"]
    assert sorted(i["paperless_id"] for i in items) == [1, 2]

    paperless.status = 401
    await _run(session_factory, settings, paperless)
    listing = web.get("/api/v1/invoices").json()
    assert listing["syncs"][0]["error_code"] == "token_rejected"
    assert len(listing["items"]) == 2  # the old cache stays


async def test_other_users_see_nothing(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    await _setup(web, settings, paperless, session_factory)
    await _run(session_factory, settings, paperless)
    for role in (Role.USER, Role.ADMIN):
        with _client(settings, paperless) as other:
            await _signed_in(other, session_factory, role=role)
            seen = other.get("/api/v1/invoices").json()
            assert (seen["items"], seen["syncs"], seen["total"], seen["open_totals"]) == (
                [],
                [],
                0,
                [],
            )
    assert web.post("/api/v1/invoices/sync").status_code == 403  # CSRF


async def test_limits_and_edge_cases(
    web: TestClient,
    settings: Settings,
    paperless: Paperless,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(web, settings, paperless, session_factory)
    monkeypatch.setattr(sync, "MAX_INVOICES", 10)
    await _run(session_factory, settings, paperless)
    listing = web.get("/api/v1/invoices").json()
    assert (len(listing["items"]), listing["syncs"][0]["truncated"]) == (10, True)

    paperless.documents = []
    await _run(session_factory, settings, paperless)
    assert web.get("/api/v1/invoices").json()["items"] == []

    async with session_factory() as db:
        await db.execute(update(PaperlessConnection).values(key_id="00000000"))
        await db.commit()
    await _run(session_factory, settings, paperless)
    assert web.get("/api/v1/invoices").json()["syncs"][0]["error_code"] == "token_unreadable"
    async with session_factory() as db:
        connection_id = await db.scalar(select(PaperlessConnection.id))
    assert connection_id is not None
    await sync.sync(session_factory, connection_id, box=None, client=_outbound(settings, paperless))
    assert web.get("/api/v1/invoices").json()["syncs"][0]["error_code"] == "encryption_unavailable"
    await sync.sync(session_factory, uuid.uuid4(), box=None, client=_outbound(settings, paperless))

    async def boom(*_: Any, **__: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(sync, "decrypt_token", lambda *_: TOKEN)
    monkeypatch.setattr(sync, "fetch", boom)
    await sync.sync(
        session_factory,
        connection_id,
        box=_box(settings),
        client=_outbound(settings, paperless),
    )
    assert web.get("/api/v1/invoices").json()["syncs"][0]["error_code"] == "sync_failed"


async def test_invalid_pages(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, paperless: Paperless
) -> None:
    from digarta.paperless.api import PaperlessError

    config = InvoiceSettings(document_type_ids=[2], only_open=False, paid_field_id=None)
    bodies: list[Any] = [[], {"count": True, "results": []}]
    for body in bodies:

        async def answer(*_: Any, body: Any = body, **__: Any) -> Any:
            return body, "3.5.1"

        monkeypatch.setattr(sync, "get_json", answer)
        with pytest.raises(PaperlessError):
            await sync.fetch(_outbound(settings, paperless), "http://paperless", "t", config)


async def test_jobs(
    web: TestClient,
    settings: Settings,
    paperless: Paperless,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(web, settings, paperless, session_factory)
    monkeypatch.setattr(tasks, "outbound_client", lambda _: _outbound(settings, paperless))
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    await tasks.sync_stale_invoices.func(_context(session_factory), timestamp=0)
    async with session_factory() as db:
        state = await db.scalar(select(InvoiceSync))
        connection_id = await db.scalar(select(PaperlessConnection.id))
    assert state is not None
    assert state.requested_at is not None
    # requested recently: not requested again
    assert (
        await sync.request_stale_syncs(
            session_factory, now=datetime.now(UTC), max_age=timedelta(hours=6)
        )
        == 0
    )
    await tasks.sync_invoices.func(_context(session_factory), connection_id=str(connection_id))
    assert web.get("/api/v1/invoices").json()["total"] == 30


async def test_unconfigured_removed_and_repeated(
    web: TestClient,
    settings: Settings,
    paperless: Paperless,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance_id = await _setup(web, settings, paperless, session_factory)
    await _run(session_factory, settings, paperless)
    async with session_factory() as db:
        await db.execute(update(InvoiceSettings).values(document_type_ids=[]))
        connection_id = await db.scalar(select(PaperlessConnection.id))
        await db.commit()
    assert connection_id is not None
    await _run(session_factory, settings, paperless)  # no types any more: the cache is emptied
    async with session_factory() as db:
        assert await db.scalar(text("SELECT count(*) FROM invoice_documents")) == 0
        await db.execute(update(InvoiceSettings).values(document_type_ids=[2]))
        await db.commit()
    # Two requests: the waiting job is not duplicated.
    assert web.post("/api/v1/invoices/sync", headers=_csrf(web)).status_code == 202
    assert web.post("/api/v1/invoices/sync", headers=_csrf(web)).status_code == 202
    async with session_factory() as db:
        jobs = await db.scalar(
            text("SELECT count(*) FROM procrastinate_jobs WHERE task_name = 'sync_invoices'")
        )
    assert jobs == 1

    async def removed(*_: Any, **__: Any) -> Any:
        async with session_factory() as db:
            await db.execute(text("DELETE FROM paperless_connections"))
            await db.commit()
        return sync.FetchResult()

    monkeypatch.setattr(sync, "fetch", removed)
    await sync.sync(
        session_factory,
        connection_id,
        box=_box(settings),
        client=_outbound(settings, paperless),
    )
    gone = web.get(f"/api/v1/invoices?instance={instance_id}").json()
    assert (gone["items"], gone["syncs"], gone["total"]) == ([], [], 0)


def _fields(paid: bool, amount: str | None, due: str | None) -> list[dict[str, Any]]:
    return [
        {"field": 7, "value": paid},
        {"field": 9, "value": amount},
        {"field": 11, "value": due},
    ]


async def test_pages_sums_and_due_dates(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    await _setup(web, settings, paperless, session_factory)
    async with session_factory() as db:
        await db.execute(update(InvoiceSettings).values(due_on_field_id=11))
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        db.add(
            PaperlessMetadata(
                connection_id=connection.id,
                kind="custom_field",
                paperless_id=9,
                name="Betrag",
                details={"data_type": "monetary", "default_currency": "CHF"},
            )
        )
        await db.commit()
    paperless.documents = [
        _doc(1, custom_fields=_fields(False, "EUR10.10", "2026-12-03")),  # overdue
        _doc(2, custom_fields=_fields(False, "EUR0.20", "2026-12-05")),  # due today
        _doc(3, custom_fields=_fields(False, "-5.00", "2026-12-20")),  # credit, default CHF
        _doc(4, custom_fields=_fields(False, None, None)),  # no amount, no due date
        _doc(5, custom_fields=_fields(True, "EUR99.00", "2026-11-01")),  # paid: never overdue
        _doc(6, custom_fields=_fields(False, "USD7.00", "2026-12-31-x")),  # invalid due date
        *(_doc(i, custom_fields=_fields(False, "EUR1.00", None)) for i in range(7, 61)),
    ]
    await _run(session_factory, settings, paperless)
    base = "/api/v1/invoices?today=2026-12-05"

    first = web.get(base).json()
    assert (first["total"], len(first["items"])) == (60, 25)
    assert first["open_totals"] == [
        {"currency": "CHF", "amount": "-5.00", "count": 1},
        {"currency": "EUR", "amount": "64.30", "count": 56},
        {"currency": "USD", "amount": "7.00", "count": 1},
    ]
    assert first["open_without_amount"] == 1
    assert [c["name"] for c in first["correspondents"]] == ["Musterbank AG"]
    seen = [i["paperless_id"] for i in first["items"]]
    for page in (2, 3):
        seen += [i["paperless_id"] for i in web.get(f"{base}&page={page}").json()["items"]]
    assert sorted(seen) == list(range(1, 61))  # nothing twice, nothing missing
    beyond = web.get(f"{base}&page=99&page_size=50").json()
    assert (beyond["page"], len(beyond["items"])) == (2, 10)
    assert len(web.get(f"{base}&page_size=100").json()["items"]) == 60
    for bad in ("page_size=30", "page=0", "page=x", "sort=title", "due=soon", "today=05.12.2026"):
        assert web.get(f"{base}&{bad}").status_code == 422

    by_due = web.get(f"{base}&sort=due&page_size=100").json()["items"]
    assert [i["paperless_id"] for i in by_due[:4]] == [5, 1, 2, 3]
    states = {i["paperless_id"]: (i["due_on"], i["due_state"]) for i in by_due}
    assert states[1] == ("2026-12-03", "overdue")
    assert states[2] == ("2026-12-05", "today")
    assert states[3] == ("2026-12-20", "upcoming")
    assert states[4] == (None, "none")
    assert states[5] == ("2026-11-01", "paid")
    assert states[6] == (None, "none")
    assert web.get(f"{base}&due=overdue").json()["total"] == 1
    assert web.get(f"{base}&due=today").json()["total"] == 1
    assert web.get(f"{base}&due=upcoming").json()["total"] == 1
    none = web.get(f"{base}&due=none").json()
    assert none["total"] == 56
    assert none["open_without_amount"] == 1
    paid = web.get(f"{base}&paid=paid").json()
    assert (paid["total"], paid["open_totals"]) == (1, [])
    later = web.get("/api/v1/invoices?today=2026-12-21&due=overdue").json()
    assert later["total"] == 3
