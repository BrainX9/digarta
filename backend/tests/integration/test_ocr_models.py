"""OCR models (0.8.0, ADR-0023) against PostgreSQL, the real render sandbox and a fake provider:
admin capabilities, manual runs per page, the privacy policy before every page (all nine class
combinations, nothing sent when refused), partial results, conflicts, ownership, automation
rules and the retention purge. Synthetic documents only."""

import io
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.models import AIModel
from digarta.ai.provider import AIError, AIErrorCode, FakeProvider
from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.documents import ocr
from digarta.documents.ocr import OcrRunner
from digarta.documents.suggestions import load_pages
from digarta.ingestion.models import Document
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.processing.models import DocumentOcrPage, DocumentText, OcrRun
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_suggestions import _model
from tests.integration.test_upload_api import UPLOAD, _client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
ADMIN = "/api/v1/admin/ai-providers"


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))
        await connection.execute(text("DELETE FROM ai_providers"))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, upload_rate_limit=50)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(admin, "provider_for", lambda *_: provider)
    return provider


def _pdf(pages: int, tag: str) -> bytes:
    pdf = FPDF()
    pdf.set_font("Helvetica", size=14)
    for number in range(pages):
        pdf.add_page()
        pdf.cell(text=f"Synthetic page {number + 1} {tag}")
    out = io.BytesIO()
    pdf.output(out)
    return out.getvalue()


async def _ocr_model(
    factory: Factory, *, privacy_class: int = 1, text_enabled: bool = True
) -> uuid.UUID:
    model_id = await _model(factory)
    async with factory() as db:
        await db.execute(
            update(AIModel)
            .where(AIModel.id == model_id)
            .values(ocr_enabled=True, privacy_class=privacy_class, text_enabled=text_enabled)
        )
        await db.commit()
    return model_id


async def _document(
    web: TestClient,
    factory: Factory,
    engine: AsyncEngine,
    *,
    pages: int = 2,
    native: tuple[int, ...] = (),
    privacy_class: int = 1,
) -> uuid.UUID:
    """A ready PDF whose pages without native text were recognised by Tesseract."""
    if "digarta_csrf" not in str(web.cookies) and "__Host-digarta_csrf" not in web.cookies:
        await _signed_in(web, factory)
    response = web.post(
        UPLOAD,
        files={"file": ("scan.pdf", _pdf(pages, uuid.uuid4().hex), "application/pdf")},
        headers=_csrf(web),
    )
    assert response.status_code == 201, response.text
    document_id = uuid.UUID(response.json()["id"])
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
    async with factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(state="READY_FOR_ANALYSIS", privacy_class=privacy_class)
        )
        for page in range(1, pages + 1):
            db.add(
                DocumentText(
                    document_id=document_id,
                    page=page,
                    source="native" if page in native else "ocr",
                    text=f"tesseract {page}" if page not in native else f"native {page}",
                    extraction_version="test",
                )
            )
        await db.commit()
    return document_id


def _start(
    web: TestClient, document_id: uuid.UUID, model_id: uuid.UUID, scope: str = "missing"
) -> Any:
    return web.post(
        f"{DOCS}/{document_id}/ocr",
        json={"model_id": str(model_id), "scope": scope},
        headers=_csrf(web),
    )


async def _run(factory: Factory, settings: Settings, run_id: str) -> None:
    """Run the job directly, as the worker would, and take it off the queue."""
    async with factory() as db:
        await db.execute(text("DELETE FROM procrastinate_jobs WHERE task_name = 'ocr_document'"))
        await db.commit()
    await OcrRunner(
        factory=factory, box=None, client=OutboundClient(Allowlist(), 5), settings=settings
    ).run(uuid.UUID(run_id))


async def test_admins_mark_ocr_models_and_users_see_them(
    web: TestClient, settings: Settings, session_factory: Factory
) -> None:
    text_model = await _model(session_factory)
    ocr_only = await _ocr_model(session_factory, text_enabled=False)
    await _signed_in(web, session_factory, role=Role.ADMIN)
    assert {m["id"] for m in web.get("/api/v1/ai/ocr-models").json()} == {str(ocr_only)}
    # An OCR-only model is not offered for suggestions or chat.
    assert {m["id"] for m in web.get("/api/v1/ai/models").json()} == {str(text_model)}
    async with session_factory() as db:
        provider_id = (await db.get_one(AIModel, text_model)).provider_id
    patched = web.patch(
        f"{ADMIN}/{provider_id}/models/{text_model}",
        json={"ocr_enabled": True},
        headers=_csrf(web),
    )
    assert (patched.json()["ocr_enabled"], patched.json()["text_enabled"]) == (True, True)
    assert {m["id"] for m in web.get("/api/v1/ai/ocr-models").json()} == {
        str(text_model),
        str(ocr_only),
    }


async def test_a_manual_run_recognises_the_pages_without_text_layer(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    model_id = await _ocr_model(session_factory)
    document_id = await _document(web, session_factory, engine, pages=3, native=(2,))
    started = _start(web, document_id, model_id)
    assert started.status_code == 202, started.text
    body = started.json()
    assert (body["status"], body["pages_total"], body["origin"]) == ("queued", 2, "manual")
    assert web.get(f"{DOCS}/{document_id}/ocr").json()["id"] == body["id"]

    fake.ocr_answers = ["Rechnung\x00 Nr. 4711\r\nSeite eins\x1b", "Seite drei"]
    await _run(session_factory, settings, body["id"])
    run = web.get(f"{DOCS}/{document_id}/ocr").json()
    assert (run["status"], run["pages_done"], run["error_code"]) == ("done", 2, None)
    assert all(r.image_png.startswith(b"\x89PNG") for r in fake.ocr_requests)
    assert len(fake.ocr_requests) == 2  # page 2 has a text layer and was not sent

    texts = web.get(f"{DOCS}/{document_id}/texts").json()
    assert [(t["page"], t["source"], t["text"]) for t in texts] == [
        (1, "ocr_model", "Rechnung Nr. 4711\nSeite eins"),
        (2, "native", "native 2"),
        (3, "ocr_model", "Seite drei"),
    ]
    async with session_factory() as db:
        assert await load_pages(db, document_id) == [t["text"] for t in texts]
        kept = list(await db.scalars(select(DocumentText.source).order_by(DocumentText.page)))
        events = list(
            await db.scalars(
                select(AuditEvent.action).where(AuditEvent.object_id == str(document_id))
            )
        )
    assert kept == ["ocr", "native", "ocr"]  # the original texts stay unchanged
    assert {"document.ocr_requested", "document.ocr"} <= set(events)

    # "all" also sends the page with a text layer; a new run replaces the model text.
    again = _start(web, document_id, model_id, scope="all")
    assert again.json()["pages_total"] == 3
    fake.ocr_answers = ["eins", "zwei", "drei"]
    await _run(session_factory, settings, again.json()["id"])
    texts = web.get(f"{DOCS}/{document_id}/texts").json()
    assert [t["text"] for t in texts] == ["eins", "zwei", "drei"]


@pytest.mark.parametrize("model_class", [1, 2, 3])
@pytest.mark.parametrize("document_class", [1, 2, 3])
async def test_the_privacy_class_decides_before_anything_is_sent(
    model_class: int,
    document_class: int,
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    model_id = await _ocr_model(session_factory, privacy_class=model_class)
    document_id = await _document(
        web, session_factory, engine, pages=1, privacy_class=document_class
    )
    started = _start(web, document_id, model_id)
    if model_class > document_class:  # ADR-0014: the model may not see this document
        assert (started.status_code, started.json()["detail"]) == (409, "privacy_class")
        assert fake.ocr_requests == []
        async with session_factory() as db:
            found = await db.scalar(select(OcrRun.id).where(OcrRun.document_id == document_id))
        assert found is None
        return
    assert started.status_code == 202
    fake.ocr_answers = ["Text"]
    await _run(session_factory, settings, started.json()["id"])
    assert len(fake.ocr_requests) == 1


async def test_a_stricter_class_before_the_run_sends_nothing(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    model_id = await _ocr_model(session_factory, privacy_class=2)
    document_id = await _document(web, session_factory, engine, pages=2, privacy_class=2)
    started = _start(web, document_id, model_id).json()
    async with session_factory() as db:
        await db.execute(update(Document).where(Document.id == document_id).values(privacy_class=1))
        await db.commit()
    await _run(session_factory, settings, started["id"])
    run = web.get(f"{DOCS}/{document_id}/ocr").json()
    assert (run["status"], run["error_code"], run["pages_done"]) == ("refused", "privacy_class", 0)
    assert fake.ocr_requests == []


async def test_a_failure_keeps_the_pages_recognised_so_far(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    model_id = await _ocr_model(session_factory)
    document_id = await _document(web, session_factory, engine, pages=3)
    started = _start(web, document_id, model_id).json()
    fake.ocr_answers = ["eins", AIError(AIErrorCode.TIMEOUT)]
    await _run(session_factory, settings, started["id"])
    run = web.get(f"{DOCS}/{document_id}/ocr").json()
    assert (run["status"], run["error_code"], run["pages_done"]) == ("partial", "ocr_timeout", 1)
    assert len(fake.ocr_requests) == 2  # stops at the first failure, no other model
    sources = [t["source"] for t in web.get(f"{DOCS}/{document_id}/texts").json()]
    assert sources == ["ocr_model", "ocr", "ocr"]
    # A repeated delivery of the finished job changes nothing.
    await _run(session_factory, settings, started["id"])
    assert len(fake.ocr_requests) == 2


async def test_conflicts_and_ownership(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    model_id = await _ocr_model(session_factory)
    text_only = await _model(session_factory)
    document_id = await _document(web, session_factory, engine, pages=1, native=(1,))
    assert _start(web, document_id, model_id).json()["detail"] == "nothing_to_recognise"
    assert _start(web, document_id, text_only).json()["detail"] == "model_unavailable"
    first = _start(web, document_id, model_id, scope="all")
    assert first.status_code == 202
    assert _start(web, document_id, model_id, scope="all").json()["detail"] == "ocr_running"
    # No AI suggestion while the text is still being recognised.
    suggestion = web.post(
        f"{DOCS}/{document_id}/suggestions", json={"model_id": str(text_only)}, headers=_csrf(web)
    )
    assert (suggestion.status_code, suggestion.json()["detail"]) == (409, "ocr_running")
    with _client(settings, Clock(datetime.now(UTC))) as other:
        await _signed_in(other, session_factory)
        assert _start(other, document_id, model_id).status_code == 404
        assert other.get(f"{DOCS}/{document_id}/ocr").status_code == 404
    async with session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == document_id).values(state="APPROVED")
        )
        await db.commit()
    await _run(session_factory, settings, first.json()["id"])  # runs; the state is not changed


def test_untrusted_text_is_cleaned() -> None:
    # Control and invisible characters go; line breaks and tabs stay.
    assert ocr.clean_text("a\x00b\x07c\r\nd\te\u200b") == "abc\nd\te"
    assert len(ocr.clean_text("x" * 100_000)) == ocr.MAX_PAGE_CHARS


async def test_the_connection_test_uses_a_synthetic_image(
    web: TestClient, session_factory: Factory, fake: FakeProvider
) -> None:
    model_id = await _ocr_model(session_factory)
    await _signed_in(web, session_factory, role=Role.ADMIN)
    async with session_factory() as db:
        provider_id = (await db.get_one(AIModel, model_id)).provider_id
    url = f"{ADMIN}/{provider_id}/models/{model_id}/ocr-test"
    fake.ocr_answers = ["DIGARTA OCR TEST\nNr. 4711", "nichts erkannt"]
    assert web.post(url, headers=_csrf(web)).json() == {
        "ok": True,
        "text": "DIGARTA OCR TEST Nr. 4711",
    }
    assert web.post(url, headers=_csrf(web)).json()["ok"] is False
    assert fake.ocr_requests[0].image_png.startswith(b"\x89PNG")


async def test_purge_removes_the_model_text(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    from datetime import timedelta

    from digarta.documents.retention import purge_expired
    from digarta.storage.layout import StorageLayout

    model_id = await _ocr_model(session_factory)
    document_id = await _document(web, session_factory, engine, pages=1)
    started = _start(web, document_id, model_id).json()
    fake.ocr_answers = ["Text"]
    await _run(session_factory, settings, started["id"])
    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(state="COMPLETED", state_changed_at=datetime.now(UTC) - timedelta(days=90))
        )
        await db.commit()
    purged = await purge_expired(
        session_factory, StorageLayout(settings.data_dir), retention_days=30, now=datetime.now(UTC)
    )
    assert purged >= 1
    async with session_factory() as db:
        left = await db.scalar(
            select(DocumentOcrPage.page).where(DocumentOcrPage.document_id == document_id)
        )
    assert left is None


async def test_an_interrupted_run_blocks_nothing(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    from datetime import timedelta

    model_id = await _ocr_model(session_factory)
    document_id = await _document(web, session_factory, engine, pages=1)
    first = _start(web, document_id, model_id).json()
    async with session_factory() as db:  # the worker stopped hours ago during the run
        await db.execute(
            update(OcrRun)
            .where(OcrRun.id == uuid.UUID(first["id"]))
            .values(status="running", created_at=datetime.now(UTC) - timedelta(hours=7))
        )
        await db.execute(text("DELETE FROM procrastinate_jobs"))
        await db.commit()
    again = _start(web, document_id, model_id)
    assert again.status_code == 202, again.text
    async with session_factory() as db:
        old = await db.get_one(OcrRun, uuid.UUID(first["id"]))
    assert (old.status, old.error_code) == ("failed", "ocr_interrupted")
