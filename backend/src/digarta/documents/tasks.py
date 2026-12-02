"""Processing jobs and the document reconciler (ADR-0002, ADR-0003).

Delivery is at least once, so every task checks the document state first and only acts
when there is something left to do.
"""

import asyncio
import contextlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import procrastinate
import structlog
from procrastinate.exceptions import AlreadyEnqueued
from procrastinate.job_context import JobContext
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.core.config import get_settings
from digarta.documents.service import (
    DOCUMENT_LOCK,
    PROCESS_QUEUEING_LOCK,
    change_state,
)
from digarta.documents.state import ErrorCode
from digarta.ingestion.models import Document, DocumentState
from digarta.jobs.app import QUEUE_MAINTENANCE, QUEUE_OCR, app
from digarta.jobs.enqueue import defer_in_transaction
from digarta.jobs.maintenance import session_factory
from digarta.storage.files import OriginalModifiedError, verify_original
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

    layout = StorageLayout(get_settings().data_dir)
    try:
        await verify_original(layout, document_id, kind, sha256)
    except OriginalModifiedError, FileNotFoundError:
        raise _Unprocessable(ErrorCode.ORIGINAL_MODIFIED) from None
    # Text extraction and OCR (#21) and e-mail processing (#22) run here; their results are
    # written as derived files, which replace earlier partial results on a retry.

    async with factory() as db:
        document = await db.get_one(Document, document_id)
        if document.state == DocumentState.OCR_PROCESSING:
            change_state(document, DocumentState.READY_FOR_ANALYSIS, now=_now())
            await db.commit()


async def _fail(factory: Factory, document_id: uuid.UUID, code: ErrorCode) -> None:
    async with factory() as db:
        document = await db.get(Document, document_id)
        if document is not None and document.state == DocumentState.OCR_PROCESSING:
            change_state(document, DocumentState.FAILED, now=_now(), error_code=code)
            await db.commit()


_ACTIVE_PROCESS_JOB = text(
    "SELECT 1 FROM procrastinate_jobs WHERE task_name = 'process_document' "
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
    requeued, interrupted = await reconcile(session_factory(context), now=_now())
    await log.ainfo("documents reconciled", requeued=requeued, interrupted=interrupted)


async def reconcile(factory: Factory, *, now: datetime) -> tuple[int, int]:
    requeued = interrupted = 0
    async with factory() as db:
        documents = list(
            await db.scalars(
                select(Document).where(
                    Document.state.in_(
                        [DocumentState.OCR_PENDING.value, DocumentState.OCR_PROCESSING.value]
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
