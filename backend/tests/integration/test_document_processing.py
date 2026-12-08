"""State machine persistence, transactional enqueueing, processing and reconciliation (#20)."""

import asyncio
import os
import signal
import subprocess
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from digarta.core.config import Settings, get_settings
from digarta.documents import service, tasks
from digarta.documents.service import MissingErrorCodeError, change_state, start_processing
from digarta.documents.state import ErrorCode, InvalidTransitionError
from digarta.ingestion.models import Document, DocumentState
from digarta.jobs import maintenance
from digarta.jobs.enqueue import defer_in_transaction
from digarta.jobs.worker import run_workers
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import Clock, _csrf, _user
from tests.integration.test_upload_api import UPLOAD, _client, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
BACKEND_DIR = Path(__file__).resolve().parents[2]
# Real time: the worker's maintenance jobs use the wall clock (for example session clean-up).
NOW = datetime.now(UTC)


@pytest.fixture(autouse=True)
async def _no_jobs(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        # The reconciler looks at all documents; start every test from an empty queue.
        await connection.execute(text("DELETE FROM documents"))


@pytest.fixture
def clock() -> Clock:
    return Clock(NOW)


@pytest.fixture
def web(database_url: str, clock: Clock) -> Iterator[TestClient]:
    with _client(Settings(database_url=database_url), clock) as client:
        yield client


async def _upload(web: TestClient, factory: Factory) -> uuid.UUID:
    if "digarta_csrf" not in str(web.cookies) and "__Host-digarta_csrf" not in web.cookies:
        await _signed_in(web, factory)
    response = web.post(
        UPLOAD, files={"file": ("a.pdf", synthetic_pdf(), "application/pdf")}, headers=_csrf(web)
    )
    assert response.status_code == 202, response.text
    assert response.json()["state"] == "OCR_PENDING"
    return uuid.UUID(response.json()["id"])


async def _jobs(engine: AsyncEngine, document_id: uuid.UUID) -> list[tuple[str, str, str, str]]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT task_name, status, queueing_lock, lock FROM procrastinate_jobs "
                "WHERE args->>'document_id' = :id ORDER BY id"
            ),
            {"id": str(document_id)},
        )
        return [(row[0], row[1], row[2], row[3]) for row in rows]


async def _document(factory: Factory, document_id: uuid.UUID) -> Document:
    async with factory() as db:
        return await db.get_one(Document, document_id)


async def _drain() -> None:
    await run_workers(get_settings(), wait=False)


async def test_upload_enqueues_processing_in_the_same_transaction(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _upload(web, session_factory)
    assert await _jobs(engine, document_id) == [
        ("process_document", "todo", f"process:{document_id}", f"document:{document_id}")
    ]
    document = await _document(session_factory, document_id)
    assert document.state == "OCR_PENDING"
    assert document.version == 1  # inserted directly in OCR_PENDING (RECEIVED is transient)


async def test_rollback_removes_document_and_job(
    session_factory: Factory, engine: AsyncEngine
) -> None:
    user = await _user(session_factory)
    document_id = uuid.uuid7()
    async with session_factory() as db:
        document = Document(
            id=document_id,
            owner_id=user.id,
            state=DocumentState.RECEIVED.value,
            kind="pdf",
            sha256="a" * 64,
            size_bytes=1,
            source="web",
        )
        db.add(document)
        await start_processing(db, document, now=NOW)
        assert len(await _jobs_in(db, document_id)) == 1  # visible inside the transaction
        await db.rollback()
    assert await _jobs(engine, document_id) == []
    async with session_factory() as db:
        assert await db.get(Document, document_id) is None


async def _jobs_in(db: AsyncSession, document_id: uuid.UUID) -> list[Any]:
    rows = await db.execute(
        text("SELECT id FROM procrastinate_jobs WHERE args->>'document_id' = :id"),
        {"id": str(document_id)},
    )
    return list(rows)


async def test_processing_reaches_ready_for_analysis(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _upload(web, session_factory)
    await _drain()
    document = await _document(session_factory, document_id)
    assert document.state == "READY_FOR_ANALYSIS"
    assert document.version == 3  # OCR_PENDING -> OCR_PROCESSING -> READY_FOR_ANALYSIS
    assert document.failed_stage is None
    assert [status for _, status, _, _ in await _jobs(engine, document_id)] == ["succeeded"]
    response = web.get(f"/api/v1/documents/{document_id}")
    assert response.status_code == 200, response.text
    listed = response.json()
    assert listed["state"] == "READY_FOR_ANALYSIS"
    assert listed["error_code"] is None


async def test_modified_original_fails_without_retry(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, data_dir: Path
) -> None:
    document_id = await _upload(web, session_factory)
    original = data_dir / "originals" / document_id.hex[-2:] / f"{document_id}.pdf"
    original.chmod(0o640)
    original.write_bytes(b"%PDF-1.7 tampered")
    await _drain()
    document = await _document(session_factory, document_id)
    assert (document.state, document.failed_stage, document.error_code, document.attempt) == (
        "FAILED",
        "ocr",
        "original_modified",
        1,
    )
    assert [status for _, status, _, _ in await _jobs(engine, document_id)] == ["succeeded"]
    listed = web.get(f"/api/v1/documents/{document_id}").json()
    assert (listed["failed_stage"], listed["error_code"]) == ("ocr", "original_modified")


async def test_missing_original_counts_as_modified(
    web: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    document_id = await _upload(web, session_factory)
    (data_dir / "originals" / document_id.hex[-2:] / f"{document_id}.pdf").unlink()
    await _drain()
    assert (await _document(session_factory, document_id)).error_code == "original_modified"


async def test_duplicate_enqueue_is_refused_and_reruns_change_nothing(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _upload(web, session_factory)
    async with session_factory() as db:
        with pytest.raises(AlreadyEnqueued):
            await defer_in_transaction(
                db,
                tasks.process_document,
                queueing_lock=f"process:{document_id}",
                document_id=str(document_id),
            )
    await _drain()
    # A late second delivery of the same job finds nothing left to do.
    await tasks.process_document.func(_context(session_factory), document_id=str(document_id))
    document = await _document(session_factory, document_id)
    assert (document.state, document.version) == ("READY_FOR_ANALYSIS", 3)
    await tasks.process_document.func(_context(session_factory), document_id=str(uuid.uuid4()))


def _context(factory: Factory, attempts: int = 0) -> Any:
    return SimpleNamespace(
        job=SimpleNamespace(attempts=attempts),
        additional_context={"session_factory": factory},
    )


async def test_concurrent_state_change_is_rejected(
    web: TestClient, session_factory: Factory
) -> None:
    document_id = await _upload(web, session_factory)
    async with session_factory() as first, session_factory() as second:
        one = await first.get_one(Document, document_id)
        two = await second.get_one(Document, document_id)
        change_state(one, DocumentState.OCR_PROCESSING, now=NOW)
        await first.commit()
        change_state(two, DocumentState.DISCARDED, now=NOW)
        with pytest.raises(StaleDataError):
            await second.commit()
    assert (await _document(session_factory, document_id)).state == "OCR_PROCESSING"


async def test_invalid_changes_are_refused(web: TestClient, session_factory: Factory) -> None:
    document_id = await _upload(web, session_factory)
    async with session_factory() as db:
        document = await db.get_one(Document, document_id)
        with pytest.raises(InvalidTransitionError):
            change_state(document, DocumentState.COMPLETED, now=NOW)
        change_state(document, DocumentState.OCR_PROCESSING, now=NOW)
        with pytest.raises(MissingErrorCodeError):
            change_state(document, DocumentState.FAILED, now=NOW)
        change_state(
            document, DocumentState.FAILED, now=NOW, error_code=ErrorCode.PROCESSING_FAILED
        )
        change_state(document, DocumentState.OCR_PENDING, now=NOW)  # retry of the ocr stage
        assert (document.failed_stage, document.error_code, document.attempt) == (None, None, 1)
        await db.commit()


@pytest.mark.parametrize(
    ("attempts", "error", "expected"),
    [
        (0, RuntimeError("boom"), ("OCR_PROCESSING", None)),  # retried later
        (tasks.PROCESS_RETRIES, RuntimeError("boom"), ("FAILED", "processing_failed")),
        (tasks.PROCESS_RETRIES, None, ("FAILED", "processing_timeout")),
    ],
)
async def test_last_attempt_marks_the_document_failed(
    web: TestClient,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
    attempts: int,
    error: Exception | None,
    expected: tuple[str, str | None],
) -> None:
    document_id = await _upload(web, session_factory)

    async def broken(*_: Any) -> None:
        if error is not None:
            raise error
        await asyncio.sleep(10)

    monkeypatch.setattr(tasks, "verify_original", broken)
    # Long enough for the switch to OCR_PROCESSING on a slow CI runner: with 0.05 s the
    # timeout could hit before it, and the document correctly stayed OCR_PENDING.
    monkeypatch.setattr(tasks, "PROCESS_TIMEOUT_SECONDS", 0.5)
    with pytest.raises((RuntimeError, TimeoutError)):
        await tasks.process_document.func(
            _context(session_factory, attempts), document_id=str(document_id)
        )
    document = await _document(session_factory, document_id)
    assert (document.state, document.error_code) == expected


async def test_reconciler_requeues_lost_jobs_and_fails_interrupted_ones(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    lost, interrupted, recent, busy = [await _upload(web, session_factory) for _ in range(4)]
    async with engine.begin() as connection:
        await connection.execute(
            text("DELETE FROM procrastinate_jobs WHERE args->>'document_id' <> :busy"),
            {"busy": str(busy)},
        )
        await connection.execute(
            update(Document)
            .where(Document.id.in_([interrupted, recent, busy]))
            .values(state="OCR_PROCESSING", state_changed_at=NOW - timedelta(minutes=5))
        )
        await connection.execute(
            update(Document)
            .where(Document.id.in_([interrupted, busy]))
            .values(state_changed_at=NOW - tasks.INTERRUPTED_AFTER)
        )
        await connection.execute(
            text("UPDATE procrastinate_jobs SET status = 'doing' WHERE args->>'document_id' = :b"),
            {"b": str(busy)},
        )

    assert await tasks.reconcile(session_factory, now=NOW) == (1, 1)
    assert [s for _, s, _, _ in await _jobs(engine, lost)] == ["todo"]
    failed = await _document(session_factory, interrupted)
    assert (failed.state, failed.error_code) == ("FAILED", "processing_interrupted")
    assert (await _document(session_factory, recent)).state == "OCR_PROCESSING"
    assert (await _document(session_factory, busy)).state == "OCR_PROCESSING"
    # Idempotent: a second run finds everything in order.
    assert await tasks.reconcile(session_factory, now=NOW) == (0, 0)


async def test_reconciler_tolerates_concurrent_enqueue(
    web: TestClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _upload(web, session_factory)

    async def no_job(*_: Any) -> bool:
        return False  # pretend the job is missing although it exists

    monkeypatch.setattr(tasks, "_has_active_job", no_job)
    assert await tasks.reconcile(session_factory, now=NOW) == (0, 0)


async def test_reconcile_task_and_start_hook(session_factory: Factory) -> None:
    await tasks.reconcile_documents.func(_context(session_factory), timestamp=0)
    from digarta.jobs.app import app

    async with app.open_async():
        await tasks.defer_reconcile_at_start()
        await tasks.defer_reconcile_at_start()  # already waiting: no error, no duplicate
    await _drain()


def _start_worker(**env: str) -> subprocess.Popen[bytes]:
    command = [sys.executable, "-m", "tests.integration.slow_processing_worker"]
    return subprocess.Popen(command, cwd=BACKEND_DIR, env={**os.environ, **env})  # noqa: S603


async def test_worker_kill_loses_nothing_and_processes_once(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = await _upload(web, session_factory)
    worker = _start_worker(DOCTEST_SLOW_SECONDS="30")
    try:
        async with asyncio.timeout(20):
            while (await _document(session_factory, document_id)).state != "OCR_PROCESSING":  # noqa: ASYNC110
                await asyncio.sleep(0.2)
    finally:
        worker.send_signal(signal.SIGKILL)
        worker.wait(timeout=10)
    assert [s for _, s, _, _ in await _jobs(engine, document_id)] == ["doing"]

    await asyncio.sleep(4)  # the dead worker's heartbeat is now older than 3 s
    monkeypatch.setattr(maintenance, "STALLED_AFTER_SECONDS", 3)
    async with session_factory() as db:
        await defer_in_transaction(db, maintenance.recover_stalled_jobs, timestamp=0)
        await db.commit()
    for _ in range(5):
        await _drain()
        if (await _document(session_factory, document_id)).state == "READY_FOR_ANALYSIS":
            break
    document = await _document(session_factory, document_id)
    assert document.state == "READY_FOR_ANALYSIS"
    # Exactly one OCR_PROCESSING and one READY_FOR_ANALYSIS change: nothing ran twice.
    assert document.version == 3
    assert [s for _, s, _, _ in await _jobs(engine, document_id)] == ["succeeded"]


def test_service_constants() -> None:
    assert service.PROCESS_QUEUEING_LOCK.format(id="x") == "process:x"


async def test_concurrent_change_during_processing_wins(
    web: TestClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = await _upload(web, session_factory)

    calls = 0

    async def meanwhile(*_: Any) -> None:
        # Something else (for example the reconciler) marks the document failed meanwhile.
        nonlocal calls
        calls += 1
        if calls > 1:  # the original is verified before and after extraction
            return
        async with session_factory() as db:
            document = await db.get_one(Document, document_id)
            change_state(
                document,
                DocumentState.FAILED,
                now=NOW,
                error_code=ErrorCode.PROCESSING_INTERRUPTED,
            )
            await db.commit()

    monkeypatch.setattr(tasks, "verify_original", meanwhile)
    await tasks.process_document.func(_context(session_factory), document_id=str(document_id))
    document = await _document(session_factory, document_id)
    assert (document.state, document.error_code) == ("FAILED", "processing_interrupted")
    await tasks._fail(session_factory, document_id, ErrorCode.PROCESSING_FAILED)  # no-op now
    assert (await _document(session_factory, document_id)).error_code == "processing_interrupted"


async def test_document_deleted_during_processing(
    web: TestClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch, data_dir: Path
) -> None:
    document_id = await _upload(web, session_factory)
    calls = 0

    async def meanwhile(*_: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:  # after extraction: the user deletes the document
            async with session_factory() as db:
                await db.delete(await db.get_one(Document, document_id))
                await db.commit()

    monkeypatch.setattr(tasks, "verify_original", meanwhile)
    await tasks.process_document.func(_context(session_factory), document_id=str(document_id))
    async with session_factory() as db:
        assert await db.get(Document, document_id) is None
    assert not (data_dir / "derived" / document_id.hex[-2:] / str(document_id)).exists()


async def _texts(engine: AsyncEngine, document_id: uuid.UUID) -> list[tuple[int, str, Any, str]]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT page, source, language, extraction_version FROM document_texts "
                "WHERE document_id = :id ORDER BY page"
            ),
            {"id": str(document_id)},
        )
        return [(row[0], row[1], row[2], row[3]) for row in rows]


async def test_pdf_text_is_stored_per_page(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, data_dir: Path
) -> None:
    document_id = await _upload(web, session_factory)
    original = data_dir / "originals" / document_id.hex[-2:] / f"{document_id}.pdf"
    before = original.read_bytes()
    await _drain()
    assert (await _document(session_factory, document_id)).state == "READY_FOR_ANALYSIS"
    [(page, source, language, version)] = await _texts(engine, document_id)
    assert (page, source, language, len(version)) == (1, "native", None, 16)
    async with engine.connect() as connection:
        stored = await connection.scalar(
            text("SELECT text FROM document_texts WHERE document_id = :id"),
            {"id": str(document_id)},
        )
    assert "Synthetic test document" in stored
    assert original.read_bytes() == before  # the original is unchanged
    assert not list((data_dir / "tmp").iterdir())  # the work directory was removed
    assert not (data_dir / "derived" / document_id.hex[-2:] / str(document_id)).exists()


async def test_ocr_result_and_pdf_are_kept(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from digarta.processing.models import TextSource
    from digarta.processing.runner import ExtractedPage, Extraction

    document_id = await _upload(web, session_factory)

    async def fake_extract(
        _source: Path, work_dir: Path, _settings: Any, **_options: Any
    ) -> Extraction:
        ocr_pdf = work_dir / "ocr.pdf"
        ocr_pdf.write_bytes(b"%PDF-1.7 synthetic OCR output")
        return Extraction(
            pages=[
                ExtractedPage(1, TextSource.NATIVE, "native page"),
                ExtractedPage(2, TextSource.OCR, "recognised page"),
            ],
            ocr_pdf=ocr_pdf,
            version="abcdef0123456789",
            languages="deu+eng",
        )

    monkeypatch.setattr(tasks, "extract_text", fake_extract)
    await tasks.process_document.func(_context(session_factory), document_id=str(document_id))
    assert await _texts(engine, document_id) == [
        (1, "native", None, "abcdef0123456789"),
        (2, "ocr", "deu+eng", "abcdef0123456789"),
    ]
    derived = data_dir / "derived" / document_id.hex[-2:] / str(document_id) / "ocr.pdf"
    assert derived.read_bytes() == b"%PDF-1.7 synthetic OCR output"


async def test_retry_replaces_earlier_text(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    from digarta.processing.models import DocumentText

    document_id = await _upload(web, session_factory)
    async with session_factory() as db:
        document = await db.get_one(Document, document_id)
        change_state(document, DocumentState.OCR_PROCESSING, now=NOW)  # an interrupted attempt
        db.add(
            DocumentText(
                document_id=document_id,
                page=7,
                source="ocr",
                language="deu",
                text="stale partial result",
                extraction_version="0" * 16,
            )
        )
        await db.commit()
    await tasks.process_document.func(_context(session_factory), document_id=str(document_id))
    assert [page for page, *_ in await _texts(engine, document_id)] == [1]


async def test_broken_pdf_fails_with_a_clear_code(
    web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    response = web.post(
        UPLOAD,
        files={"file": ("broken.pdf", b"%PDF-1.7\nbroken synthetic file\n", "application/pdf")},
        headers=_csrf(web),
    )
    document_id = uuid.UUID(response.json()["id"])
    await _drain()
    document = await _document(session_factory, document_id)
    assert (document.state, document.failed_stage, document.error_code) == (
        "FAILED",
        "ocr",
        "pdf_invalid",
    )


async def test_texts_are_deleted_with_the_document(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _upload(web, session_factory)
    await _drain()
    assert await _texts(engine, document_id)
    async with engine.begin() as connection:
        await connection.execute(
            text("DELETE FROM documents WHERE id = :id"), {"id": str(document_id)}
        )
    assert await _texts(engine, document_id) == []
