"""The only way to change a document's state; persisted with optimistic locking (ADR-0003)."""

from datetime import datetime
from typing import Final

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.documents.state import STAGE_OF, ErrorCode, Stage, transition
from digarta.ingestion.models import Document, DocumentState
from digarta.jobs.enqueue import defer_in_transaction

log = structlog.get_logger(__name__)

PROCESS_QUEUEING_LOCK: Final = "process:{id}"
DOCUMENT_LOCK: Final = "document:{id}"


class MissingErrorCodeError(ValueError):
    """Every failure needs an error code."""


def change_state(
    document: Document,
    target: DocumentState,
    *,
    now: datetime,
    error_code: ErrorCode | None = None,
) -> None:
    """Apply a validated state change to ``document`` (the caller commits).

    The ``version`` column makes a concurrent change fail with ``StaleDataError`` on flush
    instead of silently overwriting it.
    """
    current = DocumentState(document.state)
    failed_stage = Stage(document.failed_stage) if document.failed_stage else None
    transition(current, target, failed_stage=failed_stage)
    if target is DocumentState.FAILED:
        if error_code is None:
            raise MissingErrorCodeError
        document.failed_stage = STAGE_OF[current].value
        document.error_code = error_code.value
        document.attempt += 1
    else:
        document.failed_stage = None
        document.error_code = None
    document.state = target.value
    document.state_changed_at = now
    log.info(
        "document state changed",
        document_id=str(document.id),
        from_state=current.value,
        to_state=target.value,
        error_code=error_code.value if error_code else None,
    )


async def start_processing(db: AsyncSession, document: Document, *, now: datetime) -> None:
    """Move a document to OCR_PENDING and enqueue its processing job in the same transaction."""
    from digarta.documents.tasks import process_document  # tasks import this module

    change_state(document, DocumentState.OCR_PENDING, now=now)
    await db.flush()
    await defer_in_transaction(
        db,
        process_document,
        queueing_lock=PROCESS_QUEUEING_LOCK.format(id=document.id),
        lock=DOCUMENT_LOCK.format(id=document.id),
        document_id=str(document.id),
    )
