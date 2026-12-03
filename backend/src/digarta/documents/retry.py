"""Retry of a failed processing stage by the document owner (#24, ADR-0003, FR-51)."""

import uuid
from datetime import datetime

from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from digarta.audit.service import Outcome, record_event
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.documents import export
from digarta.documents.service import change_state, start_processing
from digarta.documents.state import RETRYABLE_CODES, ErrorCode, Stage
from digarta.ingestion.models import Document, DocumentState
from digarta.ingestion.queries import get_document
from digarta.ingestion.throttle import register_attempt


class RetryError(Exception):
    """``reason``: not_failed, not_retryable or conflict."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def is_retryable(document: Document) -> bool:
    return (
        document.state == DocumentState.FAILED
        and document.error_code is not None
        and ErrorCode(document.error_code) in RETRYABLE_CODES
        and document.failed_stage is not None
    )


async def retry_document(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    now: datetime,
    settings: Settings,
) -> Document:
    """FAILED -> entry state of the failed stage, with its job in the same transaction.

    Counts against the user's upload rate limit (``UploadThrottledError``), so OCR cannot be
    kept busy in a loop. Raises ``ObjectNotFoundError`` for foreign or unknown documents.
    """
    await register_attempt(db, principal.user_id, now=now, settings=settings)
    document = await get_document(db, principal, document_id)
    if document.state != DocumentState.FAILED:
        raise RetryError("not_failed")
    if document.error_code is None or ErrorCode(document.error_code) not in RETRYABLE_CODES:
        raise RetryError("not_retryable")
    stage = Stage(document.failed_stage or Stage.OCR)  # always set while FAILED
    attempt = document.attempt
    try:
        if stage is Stage.AI:
            # Back to READY_FOR_ANALYSIS: the user starts a new suggestion or edits by hand.
            change_state(document, DocumentState.READY_FOR_ANALYSIS, now=now)
        elif stage is Stage.EXPORT:
            # Always through RECONCILING: a possibly uploaded document is never sent twice.
            change_state(document, DocumentState.RECONCILING, now=now)
            await db.flush()
            await export.enqueue(db, document.id)
        else:
            await start_processing(db, document, now=now)  # FAILED -> OCR_PENDING (ADR-0003)
        await record_event(
            db,
            action="document.retry",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="document",
            object_id=str(document_id),
            details={"stage": stage.value, "attempt": attempt + 1},
        )
        await db.commit()
    except StaleDataError, AlreadyEnqueued:
        await db.rollback()  # changed concurrently, or its job is already waiting
        raise RetryError("conflict") from None
    await db.refresh(document)
    return document
