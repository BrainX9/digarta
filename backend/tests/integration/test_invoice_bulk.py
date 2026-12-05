"""Bulk status change of invoices (0.4.0) against PostgreSQL and a fake Paperless-ngx."""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.invoices import bulk, tasks
from digarta.invoices.models import InvoiceDocument, InvoiceSettings
from digarta.users.models import Role
from tests.integration import test_invoice_edit as edit
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_document_processing import _context
from tests.integration.test_invoice_edit import EditablePaperless, _ready
from tests.integration.test_invoices import _box, _client, _doc, _outbound

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
URL = "/api/v1/invoice-operations"

# Same database cleanup, settings and fake Paperless-ngx as the single-invoice editing tests.
_clean = edit._clean
settings = edit.settings
paperless = edit.paperless
web = edit.web


def _start(web: TestClient, **body: Any) -> Any:
    return web.post(URL, json=body, headers=_csrf(web))


def _key(instance_id: str, paperless_id: int) -> dict[str, Any]:
    return {"instance_id": instance_id, "paperless_id": paperless_id}


async def _run(factory: Factory, settings: Settings, paperless: EditablePaperless, op: str) -> None:
    await bulk.run(
        factory,
        uuid.UUID(op),
        box=_box(settings),
        client=_outbound(settings, paperless),
        now=datetime.now(UTC),
    )


def _fields(paperless: EditablePaperless, paperless_id: int) -> dict[int, Any]:
    doc = next(d for d in paperless.documents if d["id"] == paperless_id)
    return {f["field"]: f["value"] for f in doc["custom_fields"]}


async def test_mark_chosen_invoices_paid(
    web: TestClient, settings: Settings, paperless: EditablePaperless, session_factory: Factory
) -> None:
    paperless.documents = [_doc(1), _doc(2), _doc(3)]  # 2 is paid already
    instance_id = await _ready(web, settings, paperless, session_factory)
    items = [_key(instance_id, 1), _key(instance_id, 2), _key(instance_id, 1)]  # duplicate
    started = _start(web, action="paid", items=items, expected_count=2)
    assert started.status_code == 202, started.text
    info = started.json()
    assert (info["total"], info["pending"], info["finished"]) == (2, 2, False)
    paperless.requests.clear()

    await _run(session_factory, settings, paperless, info["id"])
    done = web.get(f"{URL}/{info['id']}").json()
    assert (done["finished"], done["updated"], done["unchanged"], done["failed"]) == (
        True,
        1,
        1,
        0,
    )
    # Only "Paid" changed; Paid on, amount, payment method stay; no correspondent sent.
    assert _fields(paperless, 1) == {7: True, 8: "o1", 9: "EUR12.50", 10: None}
    assert _fields(paperless, 3)[7] is False  # not chosen
    [patch] = [r for r in paperless.requests if r.method == "PATCH"]
    assert "correspondent" not in json.loads(patch.content)
    # The list (and its open sum) shows the new state right away.
    listing = web.get("/api/v1/invoices?paid=open").json()
    assert [i["paperless_id"] for i in listing["items"]] == [3]
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "invoice.bulk_update")
        )
    assert event is not None
    assert event.details == {"target": "paid", "updated": 1, "unchanged": 1, "failed": 0}

    # Marking open again changes the same field back, nothing else.
    again = _start(web, action="open", items=[_key(instance_id, 1)], expected_count=1).json()
    await _run(session_factory, settings, paperless, again["id"])
    assert _fields(paperless, 1) == {7: False, 8: "o1", 9: "EUR12.50", 10: None}
    await _run(session_factory, settings, paperless, again["id"])  # finished: no-op


async def test_all_filtered_with_exclusions_and_frozen_count(
    web: TestClient, settings: Settings, paperless: EditablePaperless, session_factory: Factory
) -> None:
    paperless.documents = [_doc(i) for i in range(1, 8)]  # open: 1, 3, 5, 7
    instance_id = await _ready(web, settings, paperless, session_factory)
    flt = {"paid": "open"}
    changed = _start(web, action="paid", filter=flt, expected_count=3)
    assert changed.status_code == 409
    assert changed.json()["detail"] == {"code": "selection_changed", "count": 4}

    started = _start(
        web, action="paid", filter=flt, exclude=[_key(instance_id, 5)], expected_count=3
    ).json()
    await _run(session_factory, settings, paperless, started["id"])
    assert web.get(f"{URL}/{started['id']}").json()["updated"] == 3
    assert [i for i in range(1, 8) if _fields(paperless, i)[7] is False] == [5]


async def test_refusals_and_isolation(
    web: TestClient, settings: Settings, paperless: EditablePaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    mine = [_key(instance_id, 1)]
    for body in (
        {"action": "paid", "expected_count": 1},  # neither items nor filter
        {"action": "paid", "items": mine, "filter": {}, "expected_count": 1},
        {"action": "paid", "items": mine, "exclude": mine, "expected_count": 1},
        {"action": "paid", "items": mine, "expected_count": 0},
        {"action": "delete", "items": mine, "expected_count": 1},
        {"action": "paid", "items": [_key(instance_id, 0)], "expected_count": 1},
        {"action": "paid", "items": [_key("x", 1)], "expected_count": 1},
        {
            "action": "paid",
            "items": [_key(instance_id, i) for i in range(1, 1002)],
            "expected_count": 1,
        },
    ):
        assert _start(web, **body).status_code == 422, body
    assert (
        web.post(URL, json={"action": "paid", "items": mine, "expected_count": 1}).status_code
        == 403
    )

    # Invoices of another instance or typed-in IDs are never part of the selection.
    forged = [_key(str(uuid.uuid4()), 1), _key(instance_id, 99)]
    assert _start(web, action="paid", items=forged, expected_count=2).json()["detail"] == "empty"
    partly = _start(web, action="paid", items=[*mine, *forged], expected_count=3).json()
    assert partly["detail"] == {"code": "selection_changed", "count": 1}

    started = _start(web, action="paid", items=mine, expected_count=1).json()
    assert _start(web, action="open", items=mine, expected_count=1).json()["detail"] == (
        "operation_running"
    )
    assert web.post(f"{URL}/{started['id']}/retry", headers=_csrf(web)).json()["detail"] == (
        "not_finished"
    )
    assert web.get(f"{URL}/{uuid.uuid4()}").status_code == 404
    for role in (Role.USER, Role.ADMIN):
        with _client(settings, paperless) as other:
            await _signed_in(other, session_factory, role=role)
            assert other.get(f"{URL}/{started['id']}").status_code == 404
            assert (
                other.post(f"{URL}/{started['id']}/retry", headers=_csrf(other)).status_code == 404
            )
            foreign = _start(other, action="paid", items=mine, expected_count=1)
            assert foreign.json()["detail"] == "empty"
    await _run(session_factory, settings, paperless, started["id"])
    assert web.post(f"{URL}/{started['id']}/retry", headers=_csrf(web)).json()["detail"] == (
        "nothing_to_retry"
    )


async def test_failures_partial_success_and_retry(
    web: TestClient, settings: Settings, paperless: EditablePaperless, session_factory: Factory
) -> None:
    paperless.documents = [_doc(1), _doc(3), _doc(5)]
    instance_id = await _ready(web, settings, paperless, session_factory)
    items = [_key(instance_id, i) for i in (1, 3, 5)]
    started = _start(web, action="paid", items=items, expected_count=3).json()
    # Access to invoice 5 is lost before the job runs; Paperless-ngx refuses writes.
    async with session_factory() as db:
        await db.execute(delete(InvoiceDocument).where(InvoiceDocument.paperless_id == 5))
        await db.commit()
    paperless.patch_status = 500
    await _run(session_factory, settings, paperless, started["id"])
    result = web.get(f"{URL}/{started['id']}").json()
    assert (result["updated"], result["failed"]) == (0, 3)
    codes = {f["paperless_id"]: f["error_code"] for f in result["failed_items"]}
    assert codes[5] == "not_available"
    assert codes[1] == codes[3] != "not_available"

    paperless.patch_status = 200
    retry = web.post(f"{URL}/{started['id']}/retry", headers=_csrf(web))
    assert retry.status_code == 202
    assert retry.json()["total"] == 2  # invoice 5 is no longer accessible
    await _run(session_factory, settings, paperless, retry.json()["id"])
    assert web.get(f"{URL}/{retry.json()['id']}").json()["updated"] == 2


async def test_missing_field_and_unreadable_document(
    web: TestClient, settings: Settings, paperless: EditablePaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    first = _start(web, action="paid", items=[_key(instance_id, 1)], expected_count=1).json()
    paperless.detail_status = 404
    await _run(session_factory, settings, paperless, first["id"])
    assert web.get(f"{URL}/{first['id']}").json()["failed"] == 1

    async with session_factory() as db:
        await db.execute(update(InvoiceSettings).values(paid_field_id=None))
        await db.commit()
    second = _start(web, action="paid", items=[_key(instance_id, 1)], expected_count=1).json()
    await _run(session_factory, settings, paperless, second["id"])
    [failed] = web.get(f"{URL}/{second['id']}").json()["failed_items"]
    assert failed["error_code"] == "field_missing"


async def test_invalid_answer_and_missing_key(
    web: TestClient,
    settings: Settings,
    paperless: EditablePaperless,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    op = _start(web, action="paid", items=[_key(instance_id, 1)], expected_count=1).json()

    async def nonsense(*_: Any, **__: Any) -> Any:
        return {"id": "x"}

    monkeypatch.setattr(bulk, "send_json", nonsense)
    await _run(session_factory, settings, paperless, op["id"])
    [failed] = web.get(f"{URL}/{op['id']}").json()["failed_items"]
    assert failed["error_code"] == "invalid_response"

    second = _start(web, action="paid", items=[_key(instance_id, 1)], expected_count=1).json()
    await bulk.run(
        session_factory,
        uuid.UUID(second["id"]),
        box=None,
        client=_outbound(settings, paperless),
        now=datetime.now(UTC),
    )
    [failed] = web.get(f"{URL}/{second['id']}").json()["failed_items"]
    assert failed["error_code"] == "encryption_unavailable"
    await bulk.run(  # unknown operation: nothing happens
        session_factory,
        uuid.uuid4(),
        box=None,
        client=_outbound(settings, paperless),
        now=datetime.now(UTC),
    )


def test_select_rows_and_limits() -> None:
    assert bulk.select_rows([], set()) == []


async def test_too_many(session_factory: Factory) -> None:
    row: Any = object()
    async with session_factory() as db:
        with pytest.raises(bulk.BulkError) as caught:
            await bulk.start(
                db,
                uuid.uuid4(),
                bulk.BulkAction.PAID,
                [row] * 1001,
                expected_count=None,
                now=datetime.now(UTC),
            )
    assert (caught.value.reason, caught.value.count) == ("too_many", 1001)


async def test_worker_task_runs_the_operation(
    web: TestClient, settings: Settings, paperless: EditablePaperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    op = _start(web, action="paid", items=[_key(instance_id, 1)], expected_count=1).json()
    await tasks.run_bulk_operation.func(_context(session_factory), operation_id=op["id"])
    assert web.get(f"{URL}/{op['id']}").json()["finished"] is True
