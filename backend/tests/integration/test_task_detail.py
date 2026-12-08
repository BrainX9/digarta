"""The task detail view (0.6.5, ADR-0017): GET/PUT of one document, done/reopen in the same
PATCH, the thumbnail and the admin preview setting, against a fake Paperless-ngx."""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.invoices.models import InvoiceSettings
from digarta.paperless.models import PaperlessMetadata
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_document_save import (
    LINKS,
    LONG,
    TASK,
    _clean,
    _exported,
    _prepared,
    settings,
)
from tests.integration.test_document_save import Paperless as SavingPaperless
from tests.integration.test_invoices import _client

pytestmark = pytest.mark.integration

__all__ = ["_clean", "settings"]  # fixtures shared with test_document_save

Factory = async_sessionmaker[AsyncSession]
DUE = 14
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
TASKS = "/api/v1/tasks"


class Paperless(SavingPaperless):
    """Adds the thumbnail endpoint."""

    def __init__(self) -> None:
        super().__init__()
        self.thumbnail = PNG
        self.thumbnail_status = 200

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/thumb/"):
            self.requests.append(request)
            return httpx2.Response(self.thumbnail_status, content=self.thumbnail)
        return super().__call__(request)


@pytest.fixture
def paperless() -> Paperless:
    fake = Paperless()
    first = fake.documents[0]
    first.update(tags=[3, 99], archive_serial_number=None, owner=2, added="2026-11-30T08:00:00Z")
    first["custom_fields"] += [
        {"field": 11, "value": LONG},
        {"field": 13, "value": LINKS},
        {"field": TASK, "value": True},
        {"field": DUE, "value": "2026-12-10"},
    ]
    return fake


@pytest.fixture
def web(settings: Settings, paperless: Paperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _ready(
    web: TestClient, settings: Settings, paperless: Paperless, factory: Factory
) -> uuid.UUID:
    instance_id, _ = await _prepared(web, settings, paperless, factory)
    async with factory() as db:
        connection_id = await db.scalar(select(PaperlessMetadata.connection_id))
        db.add(
            PaperlessMetadata(
                connection_id=connection_id,
                kind="custom_field",
                paperless_id=DUE,
                name="Fällig am",
                details={"data_type": "date"},
            )
        )
        await db.execute(update(InvoiceSettings).values(due_on_field_id=DUE))
        await db.commit()
    return instance_id


def _url(instance_id: uuid.UUID, paperless_id: int = 1) -> str:
    return f"{TASKS}/{instance_id}/{paperless_id}"


def _patches(paperless: Paperless) -> list[dict[str, Any]]:
    return [json.loads(r.content) for r in paperless.requests if r.method == "PATCH"]


def _form(detail: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """What the frontend sends: the loaded form with ``changes``."""
    keys = (
        "modified",
        "title",
        "created",
        "correspondent",
        "document_type",
        "tags",
        "archive_serial_number",
        "custom_fields",
    )
    return {**{k: detail[k] for k in keys}, **changes}


async def test_detail_shows_the_live_document(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    before = len(paperless.requests)
    response = web.get(_url(instance_id))
    assert response.status_code == 200, response.text
    assert len(paperless.requests) == before + 1  # one request to Paperless-ngx, nothing more
    detail = response.json()
    assert (detail["title"], detail["tags"], detail["created"]) == (
        "Rechnung 1",
        [3, 99],
        "2026-11-30",
    )
    assert detail["added"].startswith("2026-11-30T08:00:00")
    assert detail["paperless_url"] == "http://paperless:8000/documents/1/details"
    shown = {f["field"]: f["value"] for f in detail["custom_fields"]}
    assert shown[TASK] is True
    assert shown[DUE] == "2026-12-10"
    assert 11 not in shown  # too long for DIGARTA: kept, but not shown
    assert detail["locked_fields"] == [11, 13]
    assert (detail["task_field"], detail["due_field"]) == (TASK, DUE)
    assert (detail["is_invoice"], detail["is_open"], detail["preview"]) == (
        True,
        True,
        "thumbnail",
    )


async def test_done_saves_the_form_in_one_patch(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    detail = web.get(_url(instance_id)).json()
    fields = [
        f if f["field"] != DUE else {**f, "value": "2026-12-20"} for f in detail["custom_fields"]
    ]
    response = web.put(
        _url(instance_id),
        json=_form(detail, title="Rechnung Strom", custom_fields=fields, task=False),
        headers=_csrf(web),
    )
    assert response.status_code == 200, response.text
    saved = response.json()
    assert saved["changed"] == 3
    assert (saved["task"]["is_open"], saved["task"]["title"]) == (False, "Rechnung Strom")

    [body] = _patches(paperless)
    assert set(body) == {"title", "custom_fields"}
    values = {f["field"]: f["value"] for f in body["custom_fields"]}
    # Paid, payment method, amount and the values DIGARTA cannot show stay as they were.
    assert values == {
        7: False,
        8: "o1",
        9: "EUR12.50",
        10: None,
        11: LONG,
        13: LINKS,
        TASK: False,
        DUE: "2026-12-20",
    }
    async with session_factory() as db:
        action = await db.scalar(
            select(AuditEvent.action).where(AuditEvent.object_id == f"{instance_id}:1")
        )
    assert action == "paperless_document.update"

    # Reopen: only the task field changes.
    reopened = web.put(_url(instance_id), json=_form(saved["task"], task=True), headers=_csrf(web))
    assert reopened.status_code == 200, reopened.text
    assert (reopened.json()["changed"], reopened.json()["task"]["is_open"]) == (1, True)
    assert set(_patches(paperless)[1]) == {"custom_fields"}


async def test_unchanged_form_writes_nothing_and_removed_fields_go(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    detail = web.get(_url(instance_id)).json()
    same = web.put(_url(instance_id), json=_form(detail), headers=_csrf(web))
    assert same.status_code == 200, same.text
    assert same.json()["changed"] == 0
    assert _patches(paperless) == []

    without_amount = [f for f in detail["custom_fields"] if f["field"] != 9]
    removed = web.put(
        _url(instance_id), json=_form(detail, custom_fields=without_amount), headers=_csrf(web)
    )
    assert removed.json()["changed"] == 1
    [body] = _patches(paperless)
    assert {f["field"] for f in body["custom_fields"]} == {7, 8, 10, 11, 13, TASK, DUE}


async def test_conflict_validation_and_mass_assignment(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    detail = web.get(_url(instance_id)).json()

    stale = web.put(
        _url(instance_id),
        json=_form(detail, modified="2026-11-01T00:00:00Z", title="Neu"),
        headers=_csrf(web),
    )
    assert (stale.status_code, stale.json()["detail"]) == (409, "conflict")

    invalid = web.put(_url(instance_id), json=_form(detail, document_type=55), headers=_csrf(web))
    assert invalid.status_code == 409
    assert invalid.json()["detail"]["errors"] == [
        {"field": "document_type", "code": "unknown_document_type"}
    ]

    extras: list[dict[str, Any]] = [
        {"owner": 1},
        {"permissions": {}},
        {"content": "x"},
        {"storage_path": 1},
    ]
    for extra in extras:
        forbidden = web.put(_url(instance_id), json=_form(detail, **extra), headers=_csrf(web))
        assert forbidden.status_code == 422, extra
    assert _patches(paperless) == []

    no_csrf = web.put(_url(instance_id), json=_form(detail))
    assert no_csrf.status_code == 403


async def test_done_needs_a_task_field(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    detail = web.get(_url(instance_id)).json()
    async with session_factory() as db:
        await db.execute(update(InvoiceSettings).values(task_field_id=None))
        await db.commit()
    response = web.put(_url(instance_id), json=_form(detail, task=False), headers=_csrf(web))
    assert (response.status_code, response.json()["detail"]) == (409, "not_configured")
    assert _patches(paperless) == []


async def test_only_own_documents(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    assert web.get(_url(instance_id, 999)).status_code == 404  # not synced, not transferred
    assert web.get(_url(uuid.uuid4())).status_code == 404  # same ID, another instance
    with _client(settings, paperless) as other:
        await _signed_in(other, session_factory)
        assert other.get(_url(instance_id)).status_code == 404
        assert other.get(f"{_url(instance_id)}/thumbnail").status_code == 404
        put = other.put(
            _url(instance_id),
            json={"modified": "x", "title": "Fremd", "task": False},
            headers=_csrf(other),
        )
        assert put.status_code == 404
    assert _patches(paperless) == []


async def test_transferred_document_becomes_a_task(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    paperless.documents.append({**paperless.documents[1], "id": 77, "document_type": 6})
    assert web.get(_url(instance_id, 77)).status_code == 404
    await _exported(web, settings, paperless, session_factory, instance_id, 77)

    detail = web.get(_url(instance_id, 77)).json()
    assert (detail["is_open"], detail["is_invoice"]) == (False, False)
    response = web.put(_url(instance_id, 77), json=_form(detail, task=True), headers=_csrf(web))
    assert response.status_code == 200, response.text
    assert response.json()["task"]["is_open"] is True
    async with session_factory() as db:  # the task list learns about it with the next sync
        jobs = await db.scalar(
            select(func.count())
            .select_from(text("procrastinate_jobs"))
            .where(text("task_name = 'sync_invoices'"))
        )
    assert jobs == 1


async def test_thumbnail(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    response = web.get(f"{_url(instance_id)}/thumbnail")
    assert response.status_code == 200, response.text
    assert response.content == PNG
    assert response.headers["content-type"] == "image/png"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    [request] = [r for r in paperless.requests if r.url.path.endswith("/thumb/")]
    assert request.url.path == "/api/documents/1/thumb/"

    paperless.thumbnail = b"<svg onload=alert(1)>"  # not an image DIGARTA passes on
    rejected = web.get(f"{_url(instance_id)}/thumbnail")
    assert (rejected.status_code, rejected.json()["detail"]) == (409, "invalid_response")

    paperless.thumbnail_status = 404
    missing = web.get(f"{_url(instance_id)}/thumbnail")
    assert (missing.status_code, missing.json()["detail"]) == (409, "not_found")

    paperless.thumbnail, paperless.thumbnail_status = PNG, 200
    with _client(settings, paperless) as admin:
        await _signed_in(admin, session_factory, role=Role.ADMIN)
        assert admin.get("/api/v1/admin/settings/tasks").json() == {"preview": "thumbnail"}
        changed = admin.put(
            "/api/v1/admin/settings/tasks", json={"preview": "link"}, headers=_csrf(admin)
        )
        assert changed.json() == {"preview": "link"}
        assert (
            admin.put(
                "/api/v1/admin/settings/tasks", json={"preview": "pdf"}, headers=_csrf(admin)
            ).status_code
            == 422
        )
    assert web.get(_url(instance_id)).json()["preview"] == "link"
    assert web.get(f"{_url(instance_id)}/thumbnail").status_code == 404
    assert web.get("/api/v1/admin/settings/tasks").status_code == 403  # admins only
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "task.preview.update")
        )
        await db.execute(text("UPDATE system_settings SET task_preview = 'thumbnail'"))
        await db.commit()
    assert event is not None
    assert event.details == {"target": "link"}


async def test_saves_from_the_detail_view_are_history(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    """0.7.0 (ADR-0021): done, due date and other fields are separate events, names only."""
    instance_id = await _ready(web, settings, paperless, session_factory)
    detail = web.get(_url(instance_id)).json()
    fields = [
        f if f["field"] != DUE else {**f, "value": "2026-12-20"} for f in detail["custom_fields"]
    ]
    saved = web.put(
        _url(instance_id),
        json=_form(detail, title="Rechnung Strom", custom_fields=fields, task=False),
        headers=_csrf(web),
    ).json()
    web.put(_url(instance_id), json=_form(saved["task"], task=True), headers=_csrf(web))
    history = web.get(f"{_url(instance_id)}/history").json()
    events = [(e["event"], e["fields"], e["outcome"]) for e in history["events"]]
    assert sorted(events[1:]) == [
        ("done", [], "success"),
        ("due_changed", [], "success"),
        ("edited", ["title"], "success"),
    ]
    assert events[0] == ("reopened", [], "success")
    assert history["status"] == "open"
    assert "Rechnung Strom" not in json.dumps(history["events"])  # names only, no values

    # A conflict is recorded as a failed attempt and changes nothing.
    stale = web.put(
        _url(instance_id), json=_form(detail, title="Alt", task=False), headers=_csrf(web)
    )
    assert stale.status_code == 409
    latest = web.get(f"{_url(instance_id)}/history").json()
    assert (latest["events"][0]["outcome"], latest["events"][0]["error_code"]) == (
        "failure",
        "conflict",
    )
    assert latest["status"] == "open"
