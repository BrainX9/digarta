"""One way to change a Paperless-ngx document (0.6.5, ADR-0017): ``editing.save_document``
and access to documents the user transferred with DIGARTA, against a fake Paperless-ngx."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.core.crypto import generate_key
from digarta.documents.metadata import CustomFieldValue
from digarta.documents.models import DocumentApproval, DocumentExport
from digarta.ingestion.models import Document
from digarta.invoices import editing, tasklist
from digarta.invoices.models import InvoiceDocument, InvoiceSettings
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.users.models import Role, User
from tests.integration.test_auth_api import _csrf
from tests.integration.test_invoice_edit import DETAIL, EditablePaperless, _ready
from tests.integration.test_invoices import _box, _client, _outbound
from tests.integration.test_upload_api import UPLOAD, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
TASK = 12
LONG = "x" * 3000  # a value DIGARTA cannot show (longer than the cache keeps)
LINKS = list(range(1, 150))  # a document link list longer than the cache keeps


class Paperless(EditablePaperless):
    """PATCH applies every sent field, like Paperless-ngx."""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        match = DETAIL.match(request.url.path)
        if match is None or request.method != "PATCH" or self.patch_status != 200:
            return super().__call__(request)
        self.requests.append(request)
        doc = next(d for d in self.documents if d["id"] == int(match[1]))
        doc.update(json.loads(request.content))
        self.modified = doc["modified"] = "2026-12-07T10:00:00.000001Z"
        return httpx2.Response(200, content=json.dumps(doc))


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
def paperless() -> Paperless:
    fake = Paperless()
    first = fake.documents[0]
    first.update(tags=[3, 99], archive_serial_number=None, owner=2, added="2026-11-30T08:00:00Z")
    first["custom_fields"] += [
        {"field": 11, "value": LONG},
        {"field": 13, "value": LINKS},
        {"field": TASK, "value": True},
    ]
    return fake


@pytest.fixture
def web(settings: Settings, paperless: Paperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _prepared(
    web: TestClient, settings: Settings, paperless: Paperless, factory: Factory
) -> tuple[uuid.UUID, Principal]:
    instance_id = uuid.UUID(await _ready(web, settings, paperless, factory))
    async with factory() as db:
        connection_id = (await db.scalars(select(InvoiceDocument.connection_id))).first()
        db.add_all(
            PaperlessMetadata(
                connection_id=connection_id, kind=kind, paperless_id=pid, name=name, details=d
            )
            for kind, pid, name, d in [
                ("tag", 3, "Wichtig", {}),
                ("tag", 4, "Privat", {}),
                ("document_type", 6, "Brief", {}),
                ("custom_field", TASK, "Task", {"data_type": "boolean"}),
                ("custom_field", 13, "Verweise", {"data_type": "documentlink"}),
            ]
        )
        await db.execute(update(InvoiceSettings).values(task_field_id=TASK))
        await db.commit()
        user = await db.scalar(
            select(User).join(PaperlessConnection, PaperlessConnection.user_id == User.id)
        )
    assert user is not None
    principal = Principal(
        user_id=user.id, username=user.username, role=Role.USER, auth_method="session"
    )
    return instance_id, principal


def _patches(paperless: Paperless) -> list[dict[str, Any]]:
    return [json.loads(r.content) for r in paperless.requests if r.method == "PATCH"]


async def _save(
    factory: Factory,
    settings: Settings,
    paperless: Paperless,
    principal: Principal,
    instance_id: uuid.UUID,
    changes: editing.DocumentChanges,
    *,
    paperless_id: int = 1,
    modified: str | None = None,
    exported: bool = False,
) -> editing.Saved:
    client = _outbound(settings, paperless)
    async with factory() as db:
        ctx = await editing.context(
            db, principal.user_id, instance_id, paperless_id, _box(settings), exported=exported
        )
        if modified is None:
            modified = (await editing.fetch_current(client, ctx, paperless_id)).modified
        return await editing.save_document(
            db,
            principal,
            ctx,
            paperless_id,
            changes,
            modified=modified,
            client=client,
            action="paperless_document.update",
        )


async def test_sends_only_changes_and_keeps_every_other_field(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, principal = await _prepared(web, settings, paperless, session_factory)
    saved = await _save(
        session_factory,
        settings,
        paperless,
        principal,
        instance_id,
        editing.DocumentChanges(
            values={
                "title": "Rechnung 1",  # unchanged
                "created": date(2026, 12, 1),
                "correspondent": 1,  # unchanged
                "document_type": 6,
                "tags": [3, 99, 4],  # 99 is unknown to DIGARTA but was there already
                "archive_serial_number": 42,
            },
            custom_fields=[
                CustomFieldValue(field=7, value=False),  # unchanged
                CustomFieldValue(field=9, value="EUR20.00"),
            ],
            removed_fields=frozenset({10}),
        ),
    )
    [body] = _patches(paperless)
    assert set(body) == {
        "created",
        "document_type",
        "tags",
        "archive_serial_number",
        "custom_fields",
    }
    assert body["created"] == "2026-12-01"
    assert body["tags"] == [3, 4, 99]
    fields = {f["field"]: f["value"] for f in body["custom_fields"]}
    # Values DIGARTA cannot show go back exactly as Paperless-ngx sent them.
    assert fields == {7: False, 8: "o1", 9: "EUR20.00", 11: LONG, 13: LINKS, TASK: True}
    assert saved.changed == 6

    async with session_factory() as db:
        row = await db.scalar(select(InvoiceDocument).where(InvoiceDocument.paperless_id == 1))
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "paperless_document.update",
                AuditEvent.object_id == f"{instance_id}:1",
            )
        )
    assert row is not None
    assert (row.document_type_id, row.created) == (6, date(2026, 12, 1))
    assert event is not None
    assert event.details == {"count": 6}
    assert event.object_id == f"{instance_id}:1"


async def test_done_changes_only_the_task_field(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, principal = await _prepared(web, settings, paperless, session_factory)
    before = {f["field"]: f["value"] for f in paperless.documents[0]["custom_fields"]}
    await _save(
        session_factory,
        settings,
        paperless,
        principal,
        instance_id,
        editing.DocumentChanges(custom_fields=[CustomFieldValue(field=TASK, value=False)]),
    )
    [body] = _patches(paperless)
    assert set(body) == {"custom_fields"}
    after = {f["field"]: f["value"] for f in body["custom_fields"]}
    assert after == {**before, TASK: False}  # paid, payment method, amount, due date unchanged


async def test_nothing_changed_sends_nothing(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, principal = await _prepared(web, settings, paperless, session_factory)
    saved = await _save(
        session_factory,
        settings,
        paperless,
        principal,
        instance_id,
        editing.DocumentChanges(
            values={"title": "Rechnung 1", "tags": [99, 3]},
            custom_fields=[CustomFieldValue(field=TASK, value=True)],
            removed_fields=frozenset({55}),  # not on the document
        ),
    )
    assert saved.changed == 0
    assert _patches(paperless) == []


async def test_conflict_and_validation(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, principal = await _prepared(web, settings, paperless, session_factory)
    with pytest.raises(editing.InvoiceEditError) as conflict:
        await _save(
            session_factory,
            settings,
            paperless,
            principal,
            instance_id,
            editing.DocumentChanges(values={"title": "Neu"}),
            modified="2026-11-01T00:00:00Z",
        )
    assert conflict.value.reason == "conflict"

    with pytest.raises(editing.InvoiceEditError) as invalid:
        await _save(
            session_factory,
            settings,
            paperless,
            principal,
            instance_id,
            editing.DocumentChanges(
                values={"tags": [99, 98], "correspondent": 77},
                custom_fields=[
                    CustomFieldValue(field=11, value=LONG),  # unchanged: not checked again
                    CustomFieldValue(field=TASK, value="ja"),
                ],
            ),
        )
    assert invalid.value.reason == "invalid_metadata"
    assert {(e.field, e.code) for e in invalid.value.errors} == {
        ("tags[1]", "unknown_tag"),  # the new one only; 99 was there already
        ("correspondent", "unknown_correspondent"),
        ("custom_fields[1].value", "invalid_boolean"),
    }
    assert _patches(paperless) == []

    with pytest.raises(ValueError, match="not editable"):
        await _save(
            session_factory,
            settings,
            paperless,
            principal,
            instance_id,
            editing.DocumentChanges(values={"owner": 1}),
        )


async def test_complete_keeps_values_digarta_cannot_show(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, principal = await _prepared(web, settings, paperless, session_factory)
    async with session_factory() as db:
        changed = await tasklist.complete(
            db,
            principal,
            instance_id,
            1,
            box=_box(settings),
            client=_outbound(settings, paperless),
        )
    assert changed
    [body] = _patches(paperless)
    fields = {f["field"]: f["value"] for f in body["custom_fields"]}
    assert (fields[11], fields[13], fields[TASK]) == (LONG, LINKS, False)


async def _exported(
    web: TestClient,
    settings: Settings,
    paperless: Paperless,
    factory: Factory,
    instance_id: uuid.UUID,
    paperless_id: int,
) -> uuid.UUID:
    """A document of the signed-in user, transferred to ``instance_id`` as ``paperless_id``."""
    document_id = uuid.UUID(
        web.post(
            UPLOAD,
            files={"file": ("brief.pdf", synthetic_pdf(), "application/pdf")},
            headers=_csrf(web),
        ).json()["id"]
    )
    async with factory() as db:
        await db.execute(
            update(Document).where(Document.id == document_id).values(state="READY_FOR_ANALYSIS")
        )
        await db.commit()
    saved = web.post(
        f"{DOCS}/{document_id}/revisions",
        json={"base_revision": 0, "content": {"instance_id": str(instance_id), "title": "Brief"}},
        headers=_csrf(web),
    )
    assert saved.status_code == 201, saved.text
    assert (
        web.post(f"{DOCS}/{document_id}/approval", json={"revision": 1}, headers=_csrf(web))
    ).status_code == 200
    async with factory() as db:
        approval = await db.scalar(
            select(DocumentApproval).where(DocumentApproval.document_id == document_id)
        )
        assert approval is not None
        db.add(
            DocumentExport(
                document_id=document_id,
                approval_id=approval.id,
                instance_id=instance_id,
                upload_sha256="0" * 64,
                status="completed",
                result="created",
                paperless_document_id=paperless_id,
                started_at=datetime.now(UTC),
            )
        )
        await db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(state="COMPLETED", paperless_document_id=paperless_id)
        )
        await db.commit()
    return document_id


async def test_transferred_documents_are_reachable_only_with_exported(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, principal = await _prepared(web, settings, paperless, session_factory)
    paperless.documents.append({**paperless.documents[1], "id": 77, "document_type": 6})
    box = _box(settings)
    async with session_factory() as db:
        with pytest.raises(ObjectNotFoundError):  # not in the cache, not transferred
            await editing.context(db, principal.user_id, instance_id, 77, box, exported=True)

    await _exported(web, settings, paperless, session_factory, instance_id, 77)
    async with session_factory() as db:
        with pytest.raises(ObjectNotFoundError):  # invoice routes: cache only
            await editing.context(db, principal.user_id, instance_id, 77, box)
        ctx = await editing.context(db, principal.user_id, instance_id, 77, box, exported=True)
        assert ctx.instance.id == instance_id
        with pytest.raises(ObjectNotFoundError):  # the same ID on another instance
            await editing.context(db, principal.user_id, uuid.uuid4(), 77, box, exported=True)
        with pytest.raises(ObjectNotFoundError):  # another user
            await editing.context(db, uuid.uuid4(), instance_id, 77, box, exported=True)
        with pytest.raises(ObjectNotFoundError):  # another document of the same instance
            await editing.context(db, principal.user_id, instance_id, 78, box, exported=True)

    await _save(
        session_factory,
        settings,
        paperless,
        principal,
        instance_id,
        editing.DocumentChanges(custom_fields=[CustomFieldValue(field=TASK, value=True)]),
        paperless_id=77,
        exported=True,
    )
    [body] = _patches(paperless)
    assert {f["field"]: f["value"] for f in body["custom_fields"]}[TASK] is True
    async with session_factory() as db:  # not in the cache: nothing to update there
        assert (
            await db.scalar(select(InvoiceDocument).where(InvoiceDocument.paperless_id == 77))
            is None
        )
