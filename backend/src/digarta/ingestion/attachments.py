"""E-mail attachments: list them and take PDFs over as child documents (ADR-0010, #22)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Final

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai import privacy
from digarta.ai.admin import default_document_class
from digarta.audit.service import Outcome, record_event
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.documents.service import start_processing
from digarta.ingestion.models import (
    Document,
    DocumentState,
    EmailAttachment,
    UploadSource,
)
from digarta.ingestion.queries import get_document
from digarta.storage.files import delete_document_files, store_original
from digarta.storage.layout import FileKind, StorageLayout

# Attachments are known once the e-mail has been processed.
_NOT_READY: Final = frozenset(
    {
        DocumentState.RECEIVED,
        DocumentState.OCR_PENDING,
        DocumentState.OCR_PROCESSING,
        DocumentState.FAILED,
        DocumentState.DISCARDED,
    }
)
MIB: Final = 1024 * 1024


class AttachmentError(Exception):
    """``reason``: not_found, not_ready, unsupported, unavailable, already_imported, duplicate."""

    def __init__(self, reason: str, document_id: uuid.UUID | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.document_id = document_id


async def _email(db: AsyncSession, principal: Principal, document_id: uuid.UUID) -> Document:
    email = await get_document(db, principal, document_id)  # owner only, else ObjectNotFound
    if email.kind != FileKind.EML:
        raise AttachmentError("not_found")
    return email


async def list_attachments(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID
) -> list[EmailAttachment]:
    await _email(db, principal, document_id)
    result = await db.scalars(
        select(EmailAttachment)
        .where(EmailAttachment.document_id == document_id)
        .order_by(EmailAttachment.position)
    )
    return list(result)


async def _read(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as handle:
        while chunk := await asyncio.to_thread(handle.read, MIB):
            yield chunk


async def import_attachment(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    position: int,
    *,
    layout: StorageLayout,
    settings: Settings,
    now: datetime,
) -> Document:
    """Create a child document from a PDF attachment; processing starts in the same commit."""
    email = await _email(db, principal, document_id)
    if DocumentState(email.state) in _NOT_READY:
        raise AttachmentError("not_ready")
    attachment = await db.scalar(
        select(EmailAttachment)
        .where(EmailAttachment.document_id == document_id, EmailAttachment.position == position)
        .with_for_update()
    )
    if attachment is None:
        raise AttachmentError("not_found")
    if not attachment.supported:
        raise AttachmentError("unsupported")
    if attachment.child_document_id is not None:
        raise AttachmentError("already_imported", attachment.child_document_id)
    # Plain values: ORM objects expire on rollback and must not be touched afterwards.
    expected_sha256, owner_id = attachment.sha256, principal.user_id
    existing = await _existing(db, owner_id, expected_sha256)
    if existing is not None:
        raise AttachmentError("duplicate", existing)

    child_id = uuid.uuid7()
    source = layout.derived_path(document_id, f"attachment-{position}.pdf")
    try:
        stored = await store_original(
            layout,
            child_id,
            FileKind.PDF,
            _read(source),
            max_bytes=settings.upload_max_mb * MIB,
            min_free_bytes=settings.storage_min_free_mb * MIB,
        )
    except FileNotFoundError:
        raise AttachmentError("unavailable") from None
    try:
        if stored.sha256 != expected_sha256:  # the derived copy no longer matches
            raise AttachmentError("unavailable")
        child = Document(
            id=child_id,
            owner_id=owner_id,
            parent_id=email.id,
            kind=FileKind.PDF.value,
            state=DocumentState.RECEIVED.value,
            original_filename=attachment.filename,
            sha256=stored.sha256,
            size_bytes=stored.size,
            source=UploadSource.EMAIL.value,
            # Derived from the e-mail: at least as strict as the e-mail itself (ADR-0014).
            privacy_class=int(
                privacy.effective(email.privacy_class, await default_document_class(db))
            ),
        )
        db.add(child)
        attachment.child_document_id = child_id
        await record_event(
            db,
            action="document.attachment_import",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="document",
            object_id=str(child_id),
            details={"file_kind": FileKind.PDF.value, "size_bytes": stored.size},
        )
        try:
            await start_processing(db, child, now=now)
            await db.commit()
        except IntegrityError:
            await db.rollback()  # a concurrent upload of the same file won
            existing = await _existing(db, owner_id, expected_sha256)
            if existing is None:
                raise
            raise AttachmentError("duplicate", existing) from None
    except BaseException:
        await delete_document_files(layout, child_id)
        raise
    await db.refresh(child)
    return child


async def _existing(db: AsyncSession, owner_id: uuid.UUID, sha256: str) -> uuid.UUID | None:
    return await db.scalar(
        select(Document.id).where(Document.owner_id == owner_id, Document.sha256 == sha256)
    )
