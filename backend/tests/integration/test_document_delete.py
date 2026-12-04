"""Deleting a document in DIGARTA (0.2.0): owner only, never while exporting, no Paperless call."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.documents.models import DocumentChatMessage, DocumentRevision
from digarta.ingestion.models import Document
from digarta.outbound.client import OutboundClient
from digarta.processing.models import DocumentText
from digarta.storage.layout import FileKind, StorageLayout
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_revisions_api import _approve, _content, _save, _setup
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
    return Settings(database_url=database_url, upload_rate_limit=50)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def outbound(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def record(self: OutboundClient, method: str, url: str, *_: Any, **__: Any) -> Any:
        calls.append(url)
        raise AssertionError("no outbound request expected")

    monkeypatch.setattr(OutboundClient, "request", record)
    return calls


def _delete(web: TestClient, document_id: str, **headers: str) -> Any:
    return web.delete(f"{DOCS}/{document_id}", headers={**_csrf(web), **headers})


async def _exists(factory: Factory, model: type, document_id: str) -> bool:
    column = Document.id if model is Document else model.document_id  # type: ignore[attr-defined]
    async with factory() as db:
        return (
            await db.scalar(select(column).where(column == uuid.UUID(document_id)).limit(1))
        ) is not None


async def test_delete_removes_everything_in_digarta(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    outbound: list[str],
) -> None:
    document_id, instance_id, _ = await _setup(web, session_factory, engine)
    assert _save(web, document_id, _content(instance_id), 0).status_code == 201
    assert _approve(web, document_id, 1).status_code == 200  # APPROVED may be deleted
    async with session_factory() as db:
        db.add(
            DocumentText(
                document_id=uuid.UUID(document_id),
                page=1,
                source="native",
                text="Rechnung",
                extraction_version="t",
            )
        )
        db.add(
            DocumentChatMessage(
                id=uuid.uuid7(),
                document_id=uuid.UUID(document_id),
                role="user",
                content="x",
                created_at=datetime.now(UTC),
            )
        )
        await db.commit()
    layout = StorageLayout(settings.data_dir)
    assert layout.original_path(uuid.UUID(document_id), FileKind.PDF).exists()

    assert _delete(web, document_id).status_code == 204
    for model in (Document, DocumentRevision, DocumentText, DocumentChatMessage):
        assert not await _exists(session_factory, model, document_id)
    assert not layout.original_path(uuid.UUID(document_id), FileKind.PDF).exists()
    assert web.get(f"{DOCS}/{document_id}").status_code == 404
    assert _delete(web, document_id).status_code == 404
    assert outbound == []
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "document.delete", AuditEvent.object_id == document_id
            )
        )
    assert event is not None
    assert event.details == {"stage": "APPROVED", "file_kind": "pdf"}
    # The same file may be uploaded again (no minimal record keeps it as a duplicate).
    again = web.post(
        UPLOAD, files={"file": ("x.pdf", synthetic_pdf(), "application/pdf")}, headers=_csrf(web)
    )
    assert again.status_code == 202, again.text


@pytest.mark.parametrize("state", ["EXPORTING", "EXPORT_VERIFYING", "RECONCILING"])
async def test_not_while_exporting(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, state: str
) -> None:
    document_id, _, _ = await _setup(web, session_factory, engine)
    async with session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == uuid.UUID(document_id)).values(state=state)
        )
        await db.commit()
    refused = _delete(web, document_id)
    assert (refused.status_code, refused.json()["detail"]) == (409, "export_running")
    assert await _exists(session_factory, Document, document_id)


@pytest.mark.parametrize("state", ["OCR_PENDING", "OCR_PROCESSING", "AI_PROCESSING", "COMPLETED"])
async def test_allowed_states(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, state: str
) -> None:
    document_id, _, _ = await _setup(web, session_factory, engine)
    async with session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == uuid.UUID(document_id)).values(state=state)
        )
        await db.commit()
    assert _delete(web, document_id).status_code == 204


async def test_e_mail_children_stay(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    parent, _, _ = await _setup(web, session_factory, engine)
    child = web.post(
        UPLOAD,
        files={"file": ("c.pdf", synthetic_pdf("c"), "application/pdf")},
        headers=_csrf(web),
    ).json()["id"]
    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(child))
            .values(parent_id=uuid.UUID(parent))
        )
        await db.commit()
    assert _delete(web, parent).status_code == 204
    async with session_factory() as db:
        assert (await db.get_one(Document, uuid.UUID(child))).parent_id is None


async def test_access(
    web: TestClient, settings: Settings, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id, _, _ = await _setup(web, session_factory, engine)
    assert web.delete(f"{DOCS}/{document_id}").status_code == 403  # CSRF
    upload_only = _create(web)["key"]
    assert (
        web.delete(
            f"{DOCS}/{document_id}", headers={"Authorization": f"Bearer {upload_only}"}
        ).status_code
        == 403
    )
    for role in (Role.USER, Role.ADMIN):
        with _client(settings, Clock(datetime.now(UTC))) as other:
            await _signed_in(other, session_factory, role=role)
            assert _delete(other, document_id).status_code == 404
    deleter = _create(web, "Kurzbefehl", scopes=["upload", "delete"])
    assert set(deleter["scopes"]) == {"delete", "upload"}  # type: ignore[call-overload]
    assert (
        web.delete(
            f"{DOCS}/{document_id}", headers={"Authorization": f"Bearer {deleter['key']}"}
        ).status_code
        == 204
    )
    assert (
        web.post(
            "/api/v1/api-keys", json={"name": "x", "scopes": []}, headers=_csrf(web)
        ).status_code
        == 422
    )
