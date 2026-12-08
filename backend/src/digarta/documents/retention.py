"""Retention (FR-54, #40): delete the content of finished documents after the retention period.

Deleted: original and derived files, extracted text, chat, revisions, approvals (with their
export attempts), e-mail attachment rows and the original file name. Kept: a minimal record (ID,
owner, SHA-256, kind, size, state, timestamps, Paperless-ngx document ID and export result), so
duplicate detection and traceability keep working. The audit log is append-only and not affected.

Future tables with document content (for example RAG embeddings, ADR-0009) must be deleted here
as well.
"""

import uuid
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.audit.service import Outcome, record_event
from digarta.documents.models import DocumentApproval, DocumentChatMessage, DocumentRevision
from digarta.ingestion.models import Document, DocumentState, EmailAttachment
from digarta.processing.models import DocumentOcrPage, DocumentText
from digarta.rules.models import RevisionCorrection
from digarta.storage.files import delete_document_files
from digarta.storage.layout import StorageLayout

FINISHED: Final = (DocumentState.COMPLETED.value, DocumentState.DISCARDED.value)
BATCH: Final = 100


async def purge_expired(
    factory: async_sessionmaker[AsyncSession],
    layout: StorageLayout,
    *,
    retention_days: int,
    now: datetime,
) -> int:
    """Purge documents finished longer than ``retention_days`` ago; returns how many."""
    cutoff = now - timedelta(days=retention_days)
    async with factory() as db:
        ids = list(
            await db.scalars(
                select(Document.id)
                .where(
                    Document.state.in_(FINISHED),
                    Document.state_changed_at <= cutoff,
                    Document.purged_at.is_(None),
                )
                .order_by(Document.state_changed_at)
                .limit(BATCH)
            )
        )
    purged = 0
    for document_id in ids:
        async with factory() as db:
            if await _purge(db, document_id, cutoff=cutoff, now=now):
                purged += 1
        await delete_document_files(layout, document_id)
    return purged


async def _purge(
    db: AsyncSession, document_id: uuid.UUID, *, cutoff: datetime, now: datetime
) -> bool:
    document = await db.scalar(
        select(Document).where(Document.id == document_id).with_for_update(key_share=True)
    )
    if (
        document is None
        or document.state not in FINISHED
        or document.state_changed_at > cutoff
        or document.purged_at is not None
    ):
        return False  # changed meanwhile
    # Revisions and approvals are append-only; the guard allows deletes in this transaction.
    await db.execute(text("SET LOCAL digarta.purge = 'on'"))
    document.approved_revision = None
    document.approved_at = None
    document.revision_count = 0
    await db.flush()
    for model in (
        DocumentApproval,
        DocumentRevision,
        DocumentChatMessage,
        DocumentText,
        DocumentOcrPage,  # text from OCR models (0.8.0, ADR-0023)
        RevisionCorrection,  # the learning basis follows the document (0.7.0, ADR-0018)
    ):
        await db.execute(delete(model).where(model.document_id == document_id))
    await db.execute(delete(EmailAttachment).where(EmailAttachment.document_id == document_id))
    document.original_filename = None
    document.purged_at = now
    await record_event(
        db,
        action="document.purge",
        outcome=Outcome.SUCCESS,
        actor_user_id=None,
        object_type="document",
        object_id=str(document_id),
    )
    await db.commit()
    return True
