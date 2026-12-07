"""Processing jobs and the document reconciler (ADR-0002, ADR-0003).

Delivery is at least once, so every task checks the document state first and only acts
when there is something left to do.
"""

import asyncio
import contextlib
import secrets
import shutil
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import procrastinate
import structlog
from procrastinate.exceptions import AlreadyEnqueued
from procrastinate.job_context import JobContext
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.core.config import Settings, get_settings
from digarta.documents.service import (
    DOCUMENT_LOCK,
    PROCESS_QUEUEING_LOCK,
    change_state,
)
from digarta.documents.state import ErrorCode
from digarta.ingestion.models import Document, DocumentState, EmailAttachment
from digarta.jobs.app import QUEUE_MAINTENANCE, QUEUE_OCR, app
from digarta.jobs.enqueue import defer_in_transaction
from digarta.jobs.maintenance import session_factory
from digarta.processing.models import DocumentText, TextSource
from digarta.processing.runner import Extraction, ExtractionError, extract_text, limits_for
from digarta.rules import runner as automation_runner
from digarta.storage.files import (
    OriginalModifiedError,
    delete_document_files,
    store_derived,
    verify_original,
)
from digarta.storage.layout import FileKind, StorageLayout

log = structlog.get_logger(__name__)

# Three attempts in total (Procrastinate counts retries): 5 s and 10 s between them.
PROCESS_RETRIES: Final = 2
PROCESS_RETRY: Final = procrastinate.RetryStrategy(max_attempts=PROCESS_RETRIES, exponential_wait=5)
PROCESS_TIMEOUT_SECONDS: Final = 15 * 60
# OCR_PROCESSING without a job for this long counts as interrupted.
INTERRUPTED_AFTER: Final = timedelta(minutes=20)
RECONCILE_LOCK: Final = "reconcile_documents"

Factory = async_sessionmaker[AsyncSession]


class _Unprocessable(Exception):  # noqa: N818 - internal control flow, not an error type
    """A permanent problem: retrying cannot help."""

    def __init__(self, code: ErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


@app.task(
    name="process_document",
    queue=QUEUE_OCR,
    retry=PROCESS_RETRY,
    pass_context=True,
)
async def process_document(context: JobContext, document_id: str) -> None:
    """OCR_PENDING -> OCR_PROCESSING -> (processing) -> READY_FOR_ANALYSIS."""
    factory = session_factory(context)
    doc_id = uuid.UUID(document_id)
    try:
        async with asyncio.timeout(PROCESS_TIMEOUT_SECONDS):
            await _process(factory, doc_id)
    except _Unprocessable as exc:
        await _fail(factory, doc_id, exc.code)  # permanent: no retry
    except Exception as exc:
        if context.job.attempts >= PROCESS_RETRIES:  # this was the last attempt
            code = (
                ErrorCode.PROCESSING_TIMEOUT
                if isinstance(exc, TimeoutError)
                else ErrorCode.PROCESSING_FAILED
            )
            await _fail(factory, doc_id, code)
        raise


async def _process(factory: Factory, document_id: uuid.UUID) -> None:
    async with factory() as db:
        document = await db.get(Document, document_id)
        if document is None:
            await log.awarning("document vanished before processing", document_id=str(document_id))
            return
        if document.state == DocumentState.OCR_PENDING:
            change_state(document, DocumentState.OCR_PROCESSING, now=_now())
            await db.commit()
        elif document.state != DocumentState.OCR_PROCESSING:
            # Already processed (or discarded) by an earlier delivery of this job.
            await log.ainfo(
                "nothing to process", document_id=str(document_id), state=document.state
            )
            return
        kind, sha256 = FileKind(document.kind), document.sha256

    settings = get_settings()
    layout = StorageLayout(settings.data_dir)
    await _verify(layout, document_id, kind, sha256)
    extraction = await _extract(layout, document_id, kind, settings)
    await _verify(layout, document_id, kind, sha256)  # the original is still untouched

    async with factory() as db:
        document = await db.get(Document, document_id)
        if document is None:
            # Deleted while the text was extracted: remove derived files written meanwhile.
            await delete_document_files(layout, document_id)
            await log.ainfo("document deleted during processing", document_id=str(document_id))
            return
        if document.state == DocumentState.OCR_PROCESSING:
            # Replace results of an interrupted earlier attempt, in the same transaction.
            await db.execute(delete(DocumentText).where(DocumentText.document_id == document_id))
            db.add_all(
                DocumentText(
                    document_id=document_id,
                    page=page.page,
                    source=page.source.value,
                    language=extraction.languages if page.source is TextSource.OCR else None,
                    text=page.text,
                    extraction_version=extraction.version,
                )
                for page in extraction.pages
            )
            if kind is FileKind.EML:
                await _replace_attachments(db, document_id, extraction)
            change_state(document, DocumentState.READY_FOR_ANALYSIS, now=_now())
            # 0.7.0 (ADR-0019): a waiting automation continues, in the same transaction.
            await automation_runner.on_text_ready(db, document)
            await db.commit()


async def _replace_attachments(
    db: AsyncSession, document_id: uuid.UUID, extraction: Extraction
) -> None:
    """Attachments already taken over keep their link to the child document."""
    kept = {
        row.position: row.child_document_id
        for row in await db.scalars(
            select(EmailAttachment).where(EmailAttachment.document_id == document_id)
        )
    }
    await db.execute(delete(EmailAttachment).where(EmailAttachment.document_id == document_id))
    db.add_all(
        EmailAttachment(
            document_id=document_id,
            position=item.position,
            filename=item.filename,
            content_type=item.content_type,
            size_bytes=item.size_bytes,
            sha256=item.sha256,
            supported=item.supported,
            child_document_id=kept.get(item.position),
        )
        for item in extraction.attachments
    )


async def _verify(
    layout: StorageLayout, document_id: uuid.UUID, kind: FileKind, sha256: str
) -> None:
    try:
        await verify_original(layout, document_id, kind, sha256)
    except OriginalModifiedError, FileNotFoundError:
        raise _Unprocessable(ErrorCode.ORIGINAL_MODIFIED) from None


async def _extract(
    layout: StorageLayout, document_id: uuid.UUID, kind: FileKind, settings: Settings
) -> Extraction:
    """Run the sandbox in a private work directory; keep generated PDFs as derived files.

    PDFs: ``ocr.pdf`` when OCR ran. E-mails (ADR-0010): ``body.pdf`` and every supported
    attachment as ``attachment-<n>.pdf``, from which child documents are created later.
    """
    work_dir = layout.tmp / f"extract-{secrets.token_hex(8)}"
    work_dir.mkdir(mode=0o700)
    try:
        try:
            extraction = await extract_text(
                layout.original_path(document_id, kind), work_dir, settings, kind=kind
            )
        except ExtractionError as exc:
            raise _Unprocessable(ErrorCode(exc.code)) from None
        derived = [("ocr.pdf", extraction.ocr_pdf), ("body.pdf", extraction.body_pdf)]
        derived += [(f"attachment-{a.position}.pdf", a.path) for a in extraction.attachments]
        for name, path in derived:
            if path is not None:
                await store_derived(
                    layout,
                    document_id,
                    name,
                    _read_chunks(path),
                    max_bytes=limits_for(settings)["file_bytes"],
                    min_free_bytes=settings.storage_min_free_mb * 1024 * 1024,
                )
        return extraction
    finally:
        await asyncio.to_thread(shutil.rmtree, work_dir, ignore_errors=True)


async def _read_chunks(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as handle:
        while chunk := await asyncio.to_thread(handle.read, 1024 * 1024):
            yield chunk


async def _fail(factory: Factory, document_id: uuid.UUID, code: ErrorCode) -> None:
    async with factory() as db:
        document = await db.get(Document, document_id)
        if document is not None and document.state == DocumentState.OCR_PROCESSING:
            change_state(document, DocumentState.FAILED, now=_now(), error_code=code)
            await db.commit()


_ACTIVE_PROCESS_JOB = text(
    "SELECT 1 FROM procrastinate_jobs WHERE task_name IN ('process_document', 'suggest_metadata') "
    "AND status IN ('todo', 'doing') AND args->>'document_id' = :document_id LIMIT 1"
)


async def _has_active_job(db: AsyncSession, document_id: uuid.UUID) -> bool:
    return (await db.scalar(_ACTIVE_PROCESS_JOB, {"document_id": str(document_id)})) is not None


@app.periodic(cron="*/5 * * * *", periodic_id=RECONCILE_LOCK)
@app.task(
    name="reconcile_documents",
    queue=QUEUE_MAINTENANCE,
    queueing_lock=RECONCILE_LOCK,
    pass_context=True,
)
async def reconcile_documents(context: JobContext, timestamp: int = 0) -> None:
    """Recover documents whose processing job was lost; runs at worker start and every 5 min."""
    from digarta.documents.export import requeue_lost  # imports the paperless jobs

    factory = session_factory(context)
    requeued, interrupted = await reconcile(factory, now=_now())
    exports = await requeue_lost(factory)
    await log.ainfo(
        "documents reconciled", requeued=requeued, interrupted=interrupted, exports=exports
    )


async def reconcile(factory: Factory, *, now: datetime) -> tuple[int, int]:
    requeued = interrupted = 0
    async with factory() as db:
        documents = list(
            await db.scalars(
                select(Document).where(
                    Document.state.in_(
                        [
                            DocumentState.OCR_PENDING.value,
                            DocumentState.OCR_PROCESSING.value,
                            # A lost suggestion job cannot be resumed (its model is in the job):
                            # it is failed as interrupted, and the user retries (#32).
                            DocumentState.AI_PROCESSING.value,
                        ]
                    )
                )
            )
        )
        for document in documents:
            if await _has_active_job(db, document.id):
                continue
            if document.state == DocumentState.OCR_PENDING:
                try:
                    async with db.begin_nested():
                        await defer_in_transaction(
                            db,
                            process_document,
                            queueing_lock=PROCESS_QUEUEING_LOCK.format(id=document.id),
                            lock=DOCUMENT_LOCK.format(id=document.id),
                            document_id=str(document.id),
                        )
                    requeued += 1
                except AlreadyEnqueued:  # enqueued concurrently in the meantime
                    pass
            elif now - document.state_changed_at >= INTERRUPTED_AFTER:
                change_state(
                    document,
                    DocumentState.FAILED,
                    now=now,
                    error_code=ErrorCode.PROCESSING_INTERRUPTED,
                )
                interrupted += 1
        await db.commit()
    return requeued, interrupted


async def defer_reconcile_at_start() -> None:
    """Called by the worker after start-up (the app must be open)."""
    # Periodic tasks receive ``timestamp``; Procrastinate's typing does not include it.
    kwargs: dict[str, Any] = {"timestamp": 0}
    with contextlib.suppress(AlreadyEnqueued):  # already waiting: nothing to do
        await reconcile_documents.defer_async(**kwargs)
