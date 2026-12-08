"""Task history and the status filter (0.7.0 sprint 3, ADR-0021) against PostgreSQL and a
simulated Paperless-ngx: events from DIGARTA and from the sync, failures that never close a
task, done tasks in the list, and the import of earlier completions by the migration."""

import asyncio
import time
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.invoices.models import InvoiceSync, TaskEvent, TaskRecord
from digarta.paperless.models import PaperlessConnection
from tests.integration.conftest import alembic_config
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_invoices import _client, _run
from tests.integration.test_tasks import TaskPaperless, _clean, _ready, settings

pytestmark = pytest.mark.integration

__all__ = ["_clean", "settings"]

Factory = async_sessionmaker[AsyncSession]
TASKS = "/api/v1/tasks"


class HistoryPaperless(TaskPaperless):
    """``failing``: the document queries of the next sync answer 500."""

    failing = False

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if self.failing and request.url.path == "/api/documents/":
            return httpx2.Response(500)
        return super().__call__(request)


@pytest.fixture
def paperless() -> HistoryPaperless:
    return HistoryPaperless()


@pytest.fixture
def web(settings: Settings, paperless: TaskPaperless) -> Any:
    with _client(settings, paperless) as client:
        yield client


def _listing(web: TestClient, query: str = "") -> dict[int, dict[str, Any]]:
    body = web.get(f"{TASKS}?page_size=100&{query}").json()
    return {item["paperless_id"]: item for item in body["items"]}


def _history(web: TestClient, instance_id: str, paperless_id: int) -> dict[str, Any]:
    response = web.get(f"{TASKS}/{instance_id}/{paperless_id}/history")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _events(body: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [(e["event"], e["outcome"], e["origin"]) for e in body["events"]]


async def test_sync_flags_and_closes_tasks_seen_in_paperless(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    first = _history(web, instance_id, 5)
    assert first["status"] == "open"
    assert _events(first) == [("flagged", "success", "paperless")]
    assert first["flagged_at"] is not None

    # The task field is removed in Paperless-ngx: the next complete sync closes the task.
    paperless.documents[4]["custom_fields"][-1]["value"] = False
    await _run(session_factory, settings, paperless)
    closed = _history(web, instance_id, 5)
    assert closed["status"] == "done"
    assert _events(closed)[0] == ("removed", "success", "paperless")
    assert 5 not in _listing(web)
    assert _listing(web, "status=done")[5]["status"] == "done"

    # Marked again in Paperless-ngx: reopened.
    paperless.documents[4]["custom_fields"][-1]["value"] = True
    await _run(session_factory, settings, paperless)
    assert _events(_history(web, instance_id, 5))[0] == ("reopened", "success", "paperless")
    assert _listing(web)[5]["status"] == "open"


async def test_an_incomplete_sync_closes_nothing(
    web: TestClient, settings: Settings, paperless: HistoryPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    paperless.documents[4]["custom_fields"][-1]["value"] = False
    paperless.failing = True  # the next sync fails
    await _run(session_factory, settings, paperless)
    assert _history(web, instance_id, 5)["status"] == "open"
    async with session_factory() as db:
        state = await db.scalar(select(InvoiceSync))
    assert state is not None
    assert state.error_code is not None


async def test_done_in_the_list_is_history_and_filterable(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    url = f"{TASKS}/{instance_id}/5/complete"
    assert web.post(url, headers=_csrf(web)).json() == {"changed": True}
    body = _history(web, instance_id, 5)
    assert body["status"] == "done"
    assert body["events"][0] | {"created_at": None} == {
        "event": "done",
        "outcome": "success",
        "origin": "digarta",
        "by_me": True,
        "fields": [],
        "error_code": None,
        "created_at": None,
    }
    done = _listing(web, "status=done")
    assert list(done) == [5]
    assert (done[5]["title"], done[5]["kind"], done[5]["document_type"]["name"]) == (
        "Dokument 5",
        "task",
        "Brief",
    )
    assert done[5]["done_at"] is not None
    everything = _listing(web, "status=all")
    assert everything[5]["status"] == "done"
    assert everything[1]["status"] == "open"
    assert 5 not in _listing(web, "status=open")
    # Filters and paging work on done tasks too.
    assert _listing(web, "status=done&document_type=2") == {}
    paged = web.get(f"{TASKS}?status=all&page_size=25&page=1").json()
    assert paged["total"] == len(everything)
    # Paid status and other invoice data are never touched by "done".
    sent = [r for r in paperless.requests if r.method == "PATCH"]
    assert len(sent) == 1


async def test_failed_attempts_are_recorded_but_do_not_close(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    paperless.patch_status = 403
    response = web.post(f"{TASKS}/{instance_id}/5/complete", headers=_csrf(web))
    assert response.status_code == 409
    body = _history(web, instance_id, 5)
    assert body["status"] == "open"
    assert body["events"][0]["outcome"] == "failure"
    assert body["events"][0]["error_code"] == "permission_denied"
    assert 5 in _listing(web)


async def test_history_belongs_to_the_user(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    with _client(settings, paperless) as other:
        await _signed_in(other, session_factory)
        assert other.get(f"{TASKS}/{instance_id}/5/history").status_code == 404
        assert other.get(f"{TASKS}?status=done").json()["items"] == []
    assert _history(web, instance_id, 999) == {
        "status": None,
        "flagged_at": None,
        "done_at": None,
        "events": [],
    }


async def test_the_migration_imports_earlier_tasks_without_inventing_times(
    web: TestClient,
    settings: Settings,
    paperless: TaskPaperless,
    session_factory: Factory,
    engine: AsyncEngine,
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        completed = datetime(2026, 12, 6, 15, 30, tzinfo=UTC)
        db.add(
            AuditEvent(
                action="task.complete",
                outcome="success",
                actor_user_id=connection.user_id,
                object_type="paperless_document",
                object_id=f"{instance_id}:77",
                occurred_at=completed,
            )
        )
        await db.commit()
    config = alembic_config()
    await asyncio.to_thread(command.downgrade, config, "0030")
    await asyncio.to_thread(command.upgrade, config, "head")
    async with session_factory() as db:
        records = {
            r.paperless_id: r
            for r in await db.scalars(
                select(TaskRecord).where(TaskRecord.connection_id == connection.id)
            )
        }
        imported = list(await db.scalars(select(TaskEvent).where(TaskEvent.paperless_id == 77)))
    # Open tasks from the cache (1, 2, 5): open, time not known; nothing marked done by mistake.
    assert {k: (r.status, r.flagged_at) for k, r in records.items() if k != 77} == {
        1: ("open", None),
        2: ("open", None),
        5: ("open", None),
    }
    assert (records[77].status, records[77].done_at, records[77].title) == (
        "done",
        completed,
        None,
    )
    assert [(e.event, e.origin, e.created_at) for e in imported] == [("done", "import", completed)]
    done = _listing(web, "status=done")
    assert done[77]["title"] == ""  # shown as "Document #77" until it is opened


async def test_ten_thousand_done_tasks_stay_fast(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    """Performance target of the concept: the list with 10,000 entries in under 200 ms
    (asserted generously for slow CI runners; the measured time is printed)."""
    await _ready(web, settings, paperless, session_factory)
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
        now = datetime.now(UTC)
        await db.execute(
            insert(TaskRecord),
            [
                {
                    "connection_id": connection.id,
                    "paperless_id": 10_000 + i,
                    "status": "done",
                    "title": f"Erledigt {i}",
                    "correspondent_id": 1,
                    "document_type_id": 2,
                    "done_at": now,
                    "updated_at": now,
                }
                for i in range(10_000)
            ],
        )
        await db.commit()
    web.get(f"{TASKS}?status=all&page_size=25")  # warm up
    timings = []
    for _ in range(3):
        start = time.perf_counter()
        body = web.get(f"{TASKS}?status=all&page_size=25&sort=due").json()
        timings.append(time.perf_counter() - start)
    assert body["total"] >= 10_000
    assert len(body["items"]) == 25
    print(f"task list with {body['total']} entries: {min(timings) * 1000:.0f} ms")
    assert min(timings) < 2.0  # target 200 ms
