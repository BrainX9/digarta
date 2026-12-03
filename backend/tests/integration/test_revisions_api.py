"""Metadata revisions and revision-bound approval (#28, ADR-0003) against PostgreSQL."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.documents import revisions as revisions_module
from digarta.documents.models import DocumentApproval, DocumentRevision
from digarta.ingestion.models import Document
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata
from digarta.users.models import Role, User
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import UPLOAD, _client, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))
        await connection.execute(text("DELETE FROM paperless_instances"))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 2, 9, 0, tzinfo=UTC))


@pytest.fixture
def web(settings: Settings, clock: Clock) -> Iterator[TestClient]:
    with _client(settings, clock) as client:
        yield client


async def _setup(
    web: TestClient, factory: Factory, engine: AsyncEngine, *, role: Role = Role.USER
) -> tuple[str, uuid.UUID, User]:
    """A signed-in user with a processed document and a filled metadata cache."""
    user = await _signed_in(web, factory, role=role)
    response = web.post(
        UPLOAD,
        files={"file": ("Rechnung März.pdf", synthetic_pdf(), "application/pdf")},
        headers=_csrf(web),
    )
    document_id: str = response.json()["id"]
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
    instance_id = await _cache(factory, user.id)
    async with factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="READY_FOR_ANALYSIS")
        )
        await db.commit()
    return document_id, instance_id, user


async def _cache(
    factory: Factory, user_id: uuid.UUID, instance_id: uuid.UUID | None = None
) -> uuid.UUID:
    async with factory() as db:
        if instance_id is None:
            instance = PaperlessInstance(
                id=uuid.uuid7(),
                name=f"Home {uuid.uuid4().hex[:6]}",
                base_url="http://paperless:8000",
            )
            db.add(instance)
            await db.flush()
            instance_id = instance.id
        connection = PaperlessConnection(
            id=uuid.uuid7(),
            user_id=user_id,
            instance_id=instance_id,
            token_ciphertext=b"x" * 40,
            key_id="00000000",
            metadata_refreshed_at=datetime.now(UTC),
        )
        db.add(connection)
        await db.flush()
        db.add_all(
            PaperlessMetadata(
                connection_id=connection.id, kind=kind, paperless_id=pid, name=name, details=details
            )
            for kind, pid, name, details in [
                ("correspondent", 1, "ACME", {}),
                ("document_type", 2, "Rechnung", {}),
                ("tag", 3, "Posteingang", {"color": None, "is_inbox_tag": True, "parent": None}),
                ("tag", 4, "Steuer", {"color": None, "is_inbox_tag": False, "parent": None}),
                (
                    "custom_field",
                    5,
                    "Status",
                    {"data_type": "select", "select_options": [{"id": "o1", "label": "Offen"}]},
                ),
                ("custom_field", 6, "Betrag", {"data_type": "monetary"}),
            ]
        )
        await db.commit()
    return instance_id


def _content(instance_id: uuid.UUID, **fields: Any) -> dict[str, Any]:
    return {"instance_id": str(instance_id), "title": "Rechnung März", **fields}


def _save(web: TestClient, document_id: str, content: dict[str, Any], base: int) -> Any:
    return web.post(
        f"{DOCS}/{document_id}/revisions",
        json={"base_revision": base, "content": content},
        headers=_csrf(web),
    )


def _approve(web: TestClient, document_id: str, revision: int) -> Any:
    return web.post(
        f"{DOCS}/{document_id}/approval", json={"revision": revision}, headers=_csrf(web)
    )


async def _actions(factory: Factory, document_id: str) -> list[tuple[str, dict[str, Any] | None]]:
    async with factory() as db:
        events = await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.object_id == document_id, AuditEvent.action.like("document.%"))
            .order_by(AuditEvent.id)
        )
        return [(e.action, e.details) for e in events if e.action != "document.upload"]


async def test_full_flow(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, clock: Clock
) -> None:
    document_id, instance_id, user = await _setup(web, session_factory, engine)
    content = _content(
        instance_id,
        created="2026-11-30",
        correspondent=1,
        document_type=2,
        tags=[4, 3],
        archive_serial_number=17,
        custom_fields=[{"field": 6, "value": "EUR12.50"}, {"field": 5, "value": "o1"}],
    )
    first = _save(web, document_id, content, 0)
    assert first.status_code == 201, first.text
    body = first.json()
    assert body["created"] is True
    assert (body["document"]["state"], body["document"]["revision"]) == ("REVIEW_REQUIRED", 1)
    assert body["revision"]["content"]["tags"] == [3, 4]
    assert [f["field"] for f in body["revision"]["content"]["custom_fields"]] == [5, 6]

    same = _save(web, document_id, content, 1)
    assert (same.status_code, same.json()["created"], same.json()["revision"]["number"]) == (
        200,
        False,
        1,
    )

    clock.now += timedelta(minutes=1)
    approved = _approve(web, document_id, 1)
    assert approved.status_code == 200, approved.text
    info = approved.json()
    assert (info["state"], info["approved_revision"]) == ("APPROVED", 1)
    async with session_factory() as db:
        approval = await db.scalar(
            select(DocumentApproval).where(DocumentApproval.document_id == uuid.UUID(document_id))
        )
        document = await db.get_one(Document, uuid.UUID(document_id))
    assert approval is not None
    assert (approval.sha256, approval.revision_number, approval.approved_by) == (
        document.sha256,
        1,
        user.id,
    )
    assert approval.approved_at == clock.now

    changed = _save(web, document_id, {**content, "title": "Rechnung April"}, 1)
    assert changed.status_code == 201
    assert changed.json()["document"]["state"] == "REVIEW_REQUIRED"
    assert changed.json()["document"]["approved_revision"] is None
    async with session_factory() as db:
        old = await db.get_one(DocumentApproval, approval.id)
    assert (old.invalidated_at, old.invalidation_reason) == (clock.now, "changed")

    assert _approve(web, document_id, 2).json()["state"] == "APPROVED"
    revoked = web.delete(f"{DOCS}/{document_id}/approval", headers=_csrf(web))
    assert (revoked.json()["state"], revoked.json()["approved_revision"]) == (
        "REVIEW_REQUIRED",
        None,
    )

    listed = web.get(f"{DOCS}/{document_id}/revisions").json()
    assert [r["number"] for r in listed] == [2, 1]
    assert listed[0]["source"] == "manual"
    assert web.get(f"{DOCS}/{document_id}").json()["revision"] == 2
    assert await _actions(session_factory, document_id) == [
        ("document.revision.create", {"revision": 1, "reason": "manual"}),
        ("document.approve", {"revision": 1}),
        ("document.approval.invalidate", {"revision": 1, "reason": "changed"}),
        ("document.revision.create", {"revision": 2, "reason": "manual"}),
        ("document.approve", {"revision": 2}),
        ("document.approval.invalidate", {"revision": 2, "reason": "revoked"}),
    ]


async def test_outdated_revisions_and_wrong_states(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    content = _content(instance_id)
    assert _approve(web, document_id, 1).json()["detail"] == "wrong_state"
    assert _save(web, document_id, content, 1).json()["detail"] == "revision_outdated"
    _save(web, document_id, content, 0)
    stale = _save(web, document_id, {**content, "title": "Andere"}, 0)
    assert (stale.status_code, stale.json()["detail"]) == (409, "revision_outdated")
    _save(web, document_id, {**content, "title": "Neu"}, 1)
    assert _approve(web, document_id, 1).json()["detail"] == "revision_outdated"
    assert (
        web.delete(f"{DOCS}/{document_id}/approval", headers=_csrf(web)).json()["detail"]
        == "wrong_state"
    )
    async with session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == uuid.UUID(document_id)).values(state="DISCARDED")
        )
        await db.commit()
    assert _save(web, document_id, content, 2).json()["detail"] == "wrong_state"


async def test_field_errors(web: TestClient, session_factory: Factory, engine: AsyncEngine) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    response = _save(
        web,
        document_id,
        _content(instance_id, tags=[3, 99], custom_fields=[{"field": 6, "value": "12,50"}]),
        0,
    )
    assert response.status_code == 422
    assert response.json() == {
        "detail": "invalid_metadata",
        "errors": [
            {"field": "tags[1]", "code": "unknown_tag"},
            {"field": "custom_fields[0].value", "code": "invalid_amount"},
        ],
    }
    assert (
        _save(web, document_id, {"instance_id": str(instance_id), "title": ""}, 0).status_code
        == 422
    )


async def test_connection_and_cache_are_required(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    assert _save(web, document_id, _content(uuid.uuid4()), 0).json()["detail"] == "not_connected"
    async with session_factory() as db:
        await db.execute(update(PaperlessConnection).values(metadata_refreshed_at=None))
        await db.commit()
    assert (
        _save(web, document_id, _content(instance_id), 0).json()["detail"] == "metadata_unavailable"
    )


async def test_ids_of_another_users_connection_are_rejected(
    web: TestClient, settings: Settings, clock: Clock, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    async with session_factory() as db:
        await db.execute(delete(PaperlessMetadata).where(PaperlessMetadata.paperless_id == 4))
        await db.commit()
    with _client(settings, clock) as other:
        other_user = await _signed_in(other, session_factory)
        await _cache(session_factory, other_user.id, instance_id)  # the other user may use tag 4
    response = _save(web, document_id, _content(instance_id, tags=[4]), 0)
    assert response.json()["errors"] == [{"field": "tags[0]", "code": "unknown_tag"}]


async def test_approval_rechecks_ids_and_file(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, data_dir: Path
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    _save(web, document_id, _content(instance_id, tags=[4]), 0)
    async with session_factory() as db:
        await db.execute(delete(PaperlessMetadata).where(PaperlessMetadata.paperless_id == 4))
        await db.commit()
    gone = _approve(web, document_id, 1)
    assert gone.json() == {
        "detail": "metadata_changed",
        "errors": [{"field": "tags[0]", "code": "unknown_tag"}],
    }
    _save(web, document_id, _content(instance_id), 1)
    original = data_dir / "originals" / uuid.UUID(document_id).hex[-2:] / f"{document_id}.pdf"
    original.chmod(0o640)
    original.write_bytes(b"%PDF-1.7 changed")
    assert _approve(web, document_id, 2).json()["detail"] == "original_modified"
    async with session_factory() as db:
        assert (
            await db.scalar(
                select(DocumentApproval).where(
                    DocumentApproval.document_id == uuid.UUID(document_id)
                )
            )
            is None
        )


async def test_revisions_are_immutable_and_vanish_with_the_document(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    _save(web, document_id, _content(instance_id), 0)
    _approve(web, document_id, 1)
    for statement in (
        "UPDATE document_revisions SET number = 7",
        "DELETE FROM document_revisions",
        "UPDATE document_approvals SET sha256 = repeat('0', 64)",
        "DELETE FROM document_approvals",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            async with engine.begin() as connection:
                await connection.execute(text(statement))
    own = {"id": document_id}
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "UPDATE document_approvals SET invalidated_at = now(), "
                "invalidation_reason = 'revoked' WHERE document_id = :id"
            ),
            own,
        )
    with pytest.raises(DBAPIError, match="append-only"):  # only once
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE document_approvals SET invalidated_at = now() WHERE document_id = :id"
                ),
                own,
            )
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM documents WHERE id = :id"), own)
    async with session_factory() as db:
        doc = uuid.UUID(document_id)
        assert (
            await db.scalar(select(DocumentRevision).where(DocumentRevision.document_id == doc))
            is None
        )
        assert (
            await db.scalar(select(DocumentApproval).where(DocumentApproval.document_id == doc))
            is None
        )


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_other_users_cannot_see_or_change(
    web: TestClient,
    settings: Settings,
    clock: Clock,
    session_factory: Factory,
    engine: AsyncEngine,
    role: Role,
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    _save(web, document_id, _content(instance_id), 0)
    with _client(settings, clock) as other:
        other_user = await _signed_in(other, session_factory, role=role)
        await _cache(session_factory, other_user.id, instance_id)
        assert other.get(f"{DOCS}/{document_id}/revisions").status_code == 404
        assert _save(other, document_id, _content(instance_id), 1).status_code == 404
        assert _approve(other, document_id, 1).status_code == 404
        assert (
            other.delete(f"{DOCS}/{document_id}/approval", headers=_csrf(other)).status_code == 404
        )


async def test_csrf_and_api_keys(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    url = f"{DOCS}/{document_id}/revisions"
    assert (
        web.post(url, json={"base_revision": 0, "content": _content(instance_id)}).status_code
        == 403
    )
    key = _create(web)["key"]
    assert web.get(url, headers={"Authorization": f"Bearer {key}"}).status_code == 401


async def test_revision_limit(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(revisions_module, "MAX_REVISIONS", 2)
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    _save(web, document_id, _content(instance_id, title="A"), 0)
    _save(web, document_id, _content(instance_id, title="B"), 1)
    assert (
        _save(web, document_id, _content(instance_id, title="C"), 2).json()["detail"]
        == "too_many_revisions"
    )


async def test_concurrent_changes_conflict(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    real = revisions_module._current

    async def insert_meanwhile(db: AsyncSession, document: Document) -> Any:
        result = await real(db, document)
        async with engine.begin() as connection:  # another writer bypassing the row lock
            await connection.execute(
                text(
                    "INSERT INTO document_revisions (id, document_id, number, instance_id, content,"
                    " source, author_id, created_at) SELECT gen_random_uuid(), id, 1, :i, '{}',"
                    " 'manual', owner_id, now() FROM documents WHERE id = :d"
                ),
                {"i": str(instance_id), "d": document_id},
            )
        return result

    monkeypatch.setattr(revisions_module, "_current", insert_meanwhile)
    response = _save(web, document_id, _content(instance_id), 0)
    assert (response.status_code, response.json()["detail"]) == (409, "conflict")
