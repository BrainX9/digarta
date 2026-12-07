"""The task list and completing tasks (0.6.0, ADR-0015) against a fake Paperless-ngx."""

import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.core.crypto import generate_key
from digarta.invoices import tasklist
from digarta.invoices.listing import InvoiceRow
from digarta.invoices.models import InvoiceDocument, InvoiceSettings
from digarta.invoices.tasklist import TaskKind
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_invoice_edit import EditablePaperless
from tests.integration.test_invoices import _client, _doc, _run, _setup

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
TASK = 12
LETTER = 3


def _task(i: int, *, task: bool | None, paid: bool, doc_type: int = 2) -> dict[str, Any]:
    doc = _doc(i, document_type=doc_type, title=f"Dokument {i}")
    doc["custom_fields"][0]["value"] = paid
    if task is not None:
        doc["custom_fields"].append({"field": TASK, "value": task})
    return doc


class TaskPaperless(EditablePaperless):
    """Applies the two document queries of the sync like Paperless-ngx 3.5.1 would."""

    def __init__(self) -> None:
        super().__init__()
        self.documents = [
            _task(1, task=True, paid=False),  # open invoice and task
            _task(2, task=True, paid=True),  # paid invoice, still a task
            _task(3, task=None, paid=False),  # open invoice only
            _task(4, task=None, paid=True),  # paid invoice: nowhere with "only open"
            _task(5, task=True, paid=False, doc_type=LETTER),  # a letter to answer
            _task(6, task=False, paid=False, doc_type=LETTER),  # done: not fetched
        ]
        self.queries: list[dict[str, str]] = []

    def _value(self, doc: dict[str, Any], field: int) -> object:
        return next((f["value"] for f in doc["custom_fields"] if f["field"] == field), None)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path != "/api/documents/":
            return super().__call__(request)
        self.requests.append(request)
        params = dict(request.url.params)
        if params["page"] == "1":
            self.queries.append(params)
        docs = self.documents
        if "document_type__id__in" in params:
            types = {int(t) for t in params["document_type__id__in"].split(",")}
            docs = [d for d in docs if d["document_type"] in types]
            if "custom_field_query" in params:
                docs = [d for d in docs if self._value(d, 7) is not True]
        else:
            assert json.loads(params["custom_field_query"]) == [TASK, "exact", True]
            docs = [d for d in docs if self._value(d, TASK) is True]
        return httpx2.Response(200, content=json.dumps({"count": len(docs), "results": docs}))


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    key = tmp_path / "digarta.key"
    key.write_text(generate_key())
    return Settings(
        database_url=database_url, secret_key_file=key, outbound_allowed_private=("paperless",)
    )


@pytest.fixture
def paperless() -> TaskPaperless:
    return TaskPaperless()


@pytest.fixture
def web(settings: Settings, paperless: TaskPaperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _ready(
    web: TestClient,
    settings: Settings,
    paperless: TaskPaperless,
    factory: Factory,
    *,
    task_field: int | None = TASK,
) -> str:
    instance_id = await _setup(web, settings, paperless, factory, only_open=True)
    async with factory() as db:
        await db.execute(update(InvoiceSettings).values(task_field_id=task_field))
        connection_id = await db.scalar(select(PaperlessMetadata.connection_id))
        db.add(
            PaperlessMetadata(
                connection_id=connection_id,
                kind="document_type",
                paperless_id=LETTER,
                name="Brief",
                details={},
            )
        )
        await db.commit()
    await _run(factory, settings, paperless)
    return instance_id


def _kinds(listing: dict[str, Any]) -> dict[int, str]:
    return {i["paperless_id"]: i["kind"] for i in listing["items"]}


async def test_tasks_and_open_invoices_appear_once(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    await _ready(web, settings, paperless, session_factory)
    assert len(paperless.queries) == 2  # invoices, then tasks of any type
    async with session_factory() as db:
        cached = sorted(await db.scalars(select(InvoiceDocument.paperless_id)))
    assert cached == [1, 2, 3, 5]  # 1 came from both queries and is stored once

    listing = web.get("/api/v1/tasks").json()
    assert listing["show_invoices"] is True
    assert _kinds(listing) == {1: "both", 2: "task", 3: "invoice", 5: "task"}
    assert listing["total"] == 4
    letter = next(i for i in listing["items"] if i["paperless_id"] == 5)
    assert letter["document_type"] == {"id": LETTER, "name": "Brief"}
    assert letter["due_on"] is None
    assert {d["name"] for d in listing["document_types"]} == {"Brief", "Rechnung"}

    hidden = web.get("/api/v1/tasks?show_invoices=false").json()
    assert _kinds(hidden) == {1: "both", 2: "task", 5: "task"}
    assert _kinds(web.get(f"/api/v1/tasks?document_type={LETTER}").json()) == {5: "task"}
    page = web.get("/api/v1/tasks?page_size=25&page=9").json()
    assert (page["page"], page["total"]) == (1, 4)
    assert web.get("/api/v1/tasks?page_size=10").status_code == 422

    # The invoice list keeps its rules: only open invoices of the invoice types.
    invoices = web.get("/api/v1/invoices").json()
    assert sorted(i["paperless_id"] for i in invoices["items"]) == [1, 3]

    # The choice is stored per user.
    saved = web.put("/api/v1/tasks/view", json={"show_invoices": False}, headers=_csrf(web))
    assert saved.json() == {"show_invoices": False}
    stored = web.get("/api/v1/tasks").json()
    assert (stored["show_invoices"], stored["total"]) == (False, 3)


async def test_complete_changes_only_the_task_field(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    url = f"/api/v1/tasks/{instance_id}"

    done = web.post(f"{url}/1/complete", headers=_csrf(web))
    assert done.json() == {"changed": True}
    patch = json.loads(paperless.requests[-1].content)
    assert patch == {  # nothing but the task field changed; "paid" untouched
        "custom_fields": [
            {"field": 7, "value": False},
            {"field": 8, "value": "o1"},
            {"field": 9, "value": "EUR12.50"},
            {"field": 10, "value": None},
            {"field": TASK, "value": False},
        ]
    }
    # Still an open invoice, so it stays (as an invoice only) while invoices are shown.
    assert _kinds(web.get("/api/v1/tasks").json())[1] == "invoice"
    assert 1 not in _kinds(web.get("/api/v1/tasks?show_invoices=false").json())

    requests = len(paperless.requests)
    assert web.post(f"{url}/1/complete", headers=_csrf(web)).json() == {"changed": False}
    assert paperless.requests[-1].method == "GET"
    assert len(paperless.requests) == requests + 1  # read, but nothing written

    assert web.post(f"{url}/5/complete", headers=_csrf(web)).json() == {"changed": True}
    assert 5 not in _kinds(web.get("/api/v1/tasks").json())
    async with session_factory() as db:
        events = list(
            await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.action == "task.complete",
                    AuditEvent.object_id.startswith(f"{instance_id}:"),
                )
            )
        )
    assert sorted(str(e.object_id) for e in events) == [f"{instance_id}:1", f"{instance_id}:5"]


async def test_complete_errors(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    url = f"/api/v1/tasks/{instance_id}"
    assert web.post(f"{url}/6/complete", headers=_csrf(web)).status_code == 404  # not synced
    assert (
        web.post(f"/api/v1/tasks/{uuid.uuid4()}/2/complete", headers=_csrf(web)).status_code == 404
    )
    assert web.post(f"{url}/2/complete").status_code == 403  # CSRF

    paperless.patch_status = 403
    refused = web.post(f"{url}/2/complete", headers=_csrf(web))
    assert (refused.status_code, refused.json()["detail"]) == (409, "permission_denied")
    assert _kinds(web.get("/api/v1/tasks").json())[2] == "task"  # no false success

    # Another user never reaches this user's documents.
    with _client(settings, paperless) as other:
        await _signed_in(other, session_factory)
        assert other.post(f"{url}/2/complete", headers=_csrf(other)).status_code == 404
        assert other.get("/api/v1/tasks").json()["total"] == 0

    async with session_factory() as db:
        await db.execute(update(InvoiceSettings).values(task_field_id=None))
        await db.commit()
    paperless.patch_status = 200
    not_configured = web.post(f"{url}/2/complete", headers=_csrf(web))
    assert not_configured.json()["detail"] == "not_configured"


async def test_without_task_field_only_invoices_are_fetched(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    await _ready(web, settings, paperless, session_factory, task_field=None)
    assert len(paperless.queries) == 1
    assert _kinds(web.get("/api/v1/tasks").json()) == {1: "invoice", 3: "invoice"}
    assert web.get("/api/v1/tasks?show_invoices=false").json()["total"] == 0


def _row(*, task: bool, invoice: bool, paid: bool) -> InvoiceRow:
    return InvoiceRow(
        instance_id=uuid.uuid4(),
        instance_name="Heim",
        paperless_url="",
        paperless_id=1,
        title="x",
        correspondent=None,
        document_type=None,
        created=None,
        paid=paid,
        amount=None,
        payment_method=None,
        paid_on=None,
        invoice=invoice,
        task=task,
    )


@pytest.mark.parametrize(
    ("task", "open_invoice", "shown", "hidden"),
    [
        (True, True, TaskKind.BOTH, TaskKind.BOTH),
        (True, False, TaskKind.TASK, TaskKind.TASK),
        (False, True, TaskKind.INVOICE, None),
        (False, False, None, None),
    ],
)
def test_filter_table(
    task: bool, open_invoice: bool, shown: TaskKind | None, hidden: TaskKind | None
) -> None:
    row = _row(task=task, invoice=True, paid=not open_invoice)
    assert tasklist.kind(row, show_invoices=True) is shown
    assert tasklist.kind(row, show_invoices=False) is hidden
    # A paid document that is no invoice any more is shown only as a task.
    assert tasklist.kind(_row(task=False, invoice=False, paid=False), show_invoices=True) is None


async def test_metadata_names_the_task_field_only_when_visible(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    url = f"/api/v1/paperless/instances/{instance_id}/metadata"
    assert web.get(url).json()["task_field"] is None  # the user's token does not see field 12
    async with session_factory() as db:
        connection_id = await db.scalar(select(PaperlessMetadata.connection_id))
        db.add(
            PaperlessMetadata(
                connection_id=connection_id,
                kind="custom_field",
                paperless_id=TASK,
                name="Task",
                details={"data_type": "boolean"},
            )
        )
        await db.commit()
    assert web.get(url).json()["task_field"] == TASK


async def test_same_id_on_two_instances_stays_two_tasks(
    web: TestClient, settings: Settings, paperless: TaskPaperless, session_factory: Factory
) -> None:
    """Document 5 on another instance is a different document (cache key: connection + ID)."""
    home = await _ready(web, settings, paperless, session_factory)
    async with session_factory() as db:
        first = await db.scalar(select(PaperlessConnection))
        assert first is not None
        office = PaperlessInstance(id=uuid.uuid7(), name="Büro", base_url="http://paperless:8001")
        db.add(office)
        await db.flush()
        second = PaperlessConnection(
            id=uuid.uuid7(),
            user_id=first.user_id,
            instance_id=office.id,
            token_ciphertext=first.token_ciphertext,
            key_id=first.key_id,
            metadata_refreshed_at=first.metadata_refreshed_at,
        )
        db.add(second)
        await db.flush()
        db.add(InvoiceSettings(instance_id=office.id, task_field_id=TASK))
        db.add(
            InvoiceDocument(
                connection_id=second.id,
                paperless_id=5,
                title="Büro-Brief",
                custom_fields=[{"field": TASK, "value": True}],
            )
        )
        await db.commit()
        office_id = str(office.id)

    listing = web.get("/api/v1/tasks?show_invoices=false").json()
    fives = sorted(
        (i["instance_name"], i["title"]) for i in listing["items"] if i["paperless_id"] == 5
    )
    assert fives == [("Büro", "Büro-Brief"), ("Heim", "Dokument 5")]
    assert {s["instance_name"] for s in listing["syncs"]} == {"Heim", "Büro"}
    only_office = web.get(f"/api/v1/tasks?instance={office_id}").json()
    assert [i["title"] for i in only_office["items"]] == ["Büro-Brief"]

    # Completing it on one instance leaves the other one's task alone.
    assert web.post(f"/api/v1/tasks/{home}/5/complete", headers=_csrf(web)).json() == {
        "changed": True
    }
    left = web.get("/api/v1/tasks?show_invoices=false").json()["items"]
    assert [(i["instance_name"], i["paperless_id"]) for i in left if i["paperless_id"] == 5] == [
        ("Büro", 5)
    ]


async def test_tasks_show_their_due_date(
    web: TestClient,
    settings: Settings,
    paperless: TaskPaperless,
    session_factory: Factory,
) -> None:
    """0.6.5: "due on" is shared by invoices and tasks, so a letter shows it too."""
    due_field = 15
    paperless.documents[4]["custom_fields"].append({"field": due_field, "value": "2026-12-01"})
    paperless.documents[4]["custom_fields"][0]["value"] = True  # "paid" means nothing here
    await _ready(web, settings, paperless, session_factory)
    async with session_factory() as db:
        await db.execute(update(InvoiceSettings).values(due_on_field_id=due_field))
        await db.commit()
    letter = next(
        i
        for i in web.get("/api/v1/tasks?today=2026-12-04").json()["items"]
        if i["paperless_id"] == 5
    )
    assert (letter["kind"], letter["due_on"], letter["due_state"]) == ("task", "2026-12-01", "none")

    paperless.documents[4]["custom_fields"][0]["value"] = False
    await _run(session_factory, settings, paperless)
    letter = next(
        i
        for i in web.get("/api/v1/tasks?today=2026-12-04").json()["items"]
        if i["paperless_id"] == 5
    )
    assert letter["due_state"] == "overdue"
