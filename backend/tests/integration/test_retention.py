"""Retention (FR-54, #40): content of finished documents is deleted after the period."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.documents.models import DocumentChatMessage, DocumentRevision
from digarta.documents.retention import purge_expired
from digarta.ingestion.models import Document
from digarta.processing.models import DocumentText
from digarta.storage.layout import FileKind, StorageLayout
from tests.integration.test_auth_api import Clock
from tests.integration.test_revisions_api import _approve, _content, _save, _setup
from tests.integration.test_upload_api import _client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, upload_rate_limit=50)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


async def _finished(
    web: TestClient, factory: Factory, engine: AsyncEngine, *, state: str, days_ago: int
) -> str:
    document_id, instance_id, _ = await _setup(web, factory, engine)
    assert _save(web, document_id, _content(instance_id), 0).status_code == 201
    assert _approve(web, document_id, 1).status_code == 200
    async with factory() as db:
        db.add(
            DocumentText(
                document_id=uuid.UUID(document_id),
                page=1,
                source="native",
                text="Rechnung",
                extraction_version="test",
            )
        )
        db.add(
            DocumentChatMessage(
                id=uuid.uuid7(),
                document_id=uuid.UUID(document_id),
                role="user",
                content="Hallo",
                created_at=datetime.now(UTC),
            )
        )
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state=state, state_changed_at=datetime.now(UTC) - timedelta(days=days_ago))
        )
        await db.commit()
    return document_id


async def _count(factory: Factory, model: type, document_id: str) -> int:
    table = model.__tablename__  # type: ignore[attr-defined]
    async with factory() as db:
        result = await db.execute(
            text(f"SELECT count(*) FROM {table} WHERE document_id = :d"),  # noqa: S608 - fixed names
            {"d": uuid.UUID(document_id)},
        )
        return int(result.scalar_one())


async def test_expired_content_is_purged(
    web: TestClient, settings: Settings, session_factory: Factory, engine: AsyncEngine
) -> None:
    layout = StorageLayout(settings.data_dir)
    expired = await _finished(web, session_factory, engine, state="COMPLETED", days_ago=31)
    recent = await _finished(web, session_factory, engine, state="DISCARDED", days_ago=5)
    open_ = await _finished(web, session_factory, engine, state="REVIEW_REQUIRED", days_ago=90)
    assert layout.original_path(uuid.UUID(expired), FileKind.PDF).exists()

    now = datetime.now(UTC)
    factory = session_factory
    assert await purge_expired(factory, layout, retention_days=30, now=now) == 1
    assert await purge_expired(factory, layout, retention_days=30, now=now) == 0  # idempotent

    async with factory() as db:
        purged = await db.get_one(Document, uuid.UUID(expired))
        assert (purged.original_filename, purged.revision_count, purged.state) == (
            None,
            0,
            "COMPLETED",
        )
        assert purged.purged_at is not None
        assert purged.sha256
    assert not layout.original_path(uuid.UUID(expired), FileKind.PDF).exists()
    for model in (DocumentRevision, DocumentText, DocumentChatMessage):
        assert await _count(factory, model, expired) == 0
        assert await _count(factory, model, recent) > 0
        assert await _count(factory, model, open_) > 0
    async with factory() as db:
        actions = list(
            await db.scalars(select(AuditEvent.action).where(AuditEvent.object_id == expired))
        )
    assert "document.purge" in actions

    # A zero-day period purges at once; unfinished documents never.
    assert await purge_expired(factory, layout, retention_days=0, now=now) == 1
    # The API (the signed-in user owns the last document): marked, no preview, no text.
    info = web.get(f"{DOCS}/{open_}").json()
    assert info["purged"] is False
    async with factory() as db:
        await db.execute(
            update(Document).where(Document.id == uuid.UUID(open_)).values(state="DISCARDED")
        )
        await db.commit()
    assert await purge_expired(factory, layout, retention_days=0, now=now) == 1
    assert web.get(f"{DOCS}/{open_}").json()["purged"] is True
    assert web.get(f"{DOCS}/{open_}/preview").status_code == 410
    assert web.get(f"{DOCS}/{open_}/texts").json() == []


async def test_revisions_stay_append_only_outside_the_purge(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _finished(web, session_factory, engine, state="COMPLETED", days_ago=1)
    async with session_factory() as db:
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(
                text("DELETE FROM document_revisions WHERE document_id = :d"),
                {"d": uuid.UUID(document_id)},
            )


async def test_a_document_changed_meanwhile_is_skipped(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from digarta.documents import retention

    await _finished(web, session_factory, engine, state="COMPLETED", days_ago=40)
    original = retention._purge

    async def reopened(db: AsyncSession, document: uuid.UUID, **kwargs: datetime) -> bool:
        await db.execute(
            update(Document).where(Document.id == document).values(state="REVIEW_REQUIRED")
        )
        return await original(db, document, **kwargs)

    monkeypatch.setattr(retention, "_purge", reopened)
    layout = StorageLayout(settings.data_dir)
    assert (
        await purge_expired(session_factory, layout, retention_days=30, now=datetime.now(UTC)) == 0
    )
