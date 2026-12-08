"""Accepting an upload: limits, type detection, write-once storage, duplicate detection."""

import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from enum import StrEnum
from typing import Final

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai.admin import default_document_class
from digarta.audit.service import Outcome, record_event
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.documents.service import start_processing
from digarta.ingestion.detect import HEAD_BYTES, UnsupportedFileTypeError, detect_kind
from digarta.ingestion.filenames import sanitize_filename
from digarta.ingestion.models import Document, DocumentState, UploadSource
from digarta.ingestion.multipart import FileUpload, MalformedUploadError
from digarta.ingestion.throttle import register_attempt
from digarta.rules import automations
from digarta.storage.files import (
    FileTooLargeError,
    StorageFullError,
    delete_document_files,
    store_original,
)
from digarta.storage.layout import StorageLayout

MIB: Final = 1024 * 1024
# Allowance for multipart boundaries and part headers when checking Content-Length.
MULTIPART_OVERHEAD: Final = 64 * 1024


class RejectReason(StrEnum):
    TOO_LARGE = "too_large"
    UNSUPPORTED_TYPE = "unsupported_type"
    MALFORMED = "malformed"
    DUPLICATE = "duplicate"
    STORAGE_FULL = "storage_full"


class UploadRejectedError(Exception):
    def __init__(self, reason: RejectReason, document_id: uuid.UUID | None = None) -> None:
        super().__init__(reason.value)
        self.reason = reason
        self.document_id = document_id  # the existing document for duplicates


async def _split_head(chunks: AsyncIterator[bytes]) -> tuple[bytes, AsyncIterator[bytes]]:
    """Read the first ``HEAD_BYTES`` for type detection; return them with the whole stream."""
    head = bytearray()
    while len(head) < HEAD_BYTES:
        try:
            head += await anext(chunks)
        except StopAsyncIteration:
            break

    async def everything() -> AsyncIterator[bytes]:
        yield bytes(head)
        async for chunk in chunks:
            yield chunk

    return bytes(head), everything()


async def receive_upload(
    db: AsyncSession,
    principal: Principal,
    *,
    body: AsyncIterator[bytes],
    content_type: str | None,
    content_length: int | None,
    layout: StorageLayout,
    settings: Settings,
    now: datetime,
) -> Document:
    """Store an uploaded PDF or e-mail as a new document and start its processing.

    The document is created in ``RECEIVED`` and, in the same transaction, moved to
    ``OCR_PENDING`` with its processing job enqueued.

    Raises ``UploadThrottledError`` (not counted) or ``UploadRejectedError`` (audited).
    """
    await register_attempt(db, principal.user_id, now=now, settings=settings)
    try:
        return await _accept(
            db,
            principal,
            body=body,
            content_type=content_type,
            content_length=content_length,
            layout=layout,
            settings=settings,
            now=now,
        )
    except UploadRejectedError as exc:
        await db.rollback()
        await record_event(
            db,
            action="document.upload",
            outcome=Outcome.FAILURE,
            actor_user_id=principal.user_id,
            object_type="document" if exc.document_id else None,
            object_id=str(exc.document_id) if exc.document_id else None,
            details={"reason": exc.reason.value, "auth_method": principal.auth_method},
        )
        await db.commit()
        raise


async def _accept(
    db: AsyncSession,
    principal: Principal,
    *,
    body: AsyncIterator[bytes],
    content_type: str | None,
    content_length: int | None,
    layout: StorageLayout,
    settings: Settings,
    now: datetime,
) -> Document:
    max_bytes = settings.upload_max_mb * MIB
    if content_length is not None and content_length > max_bytes + MULTIPART_OVERHEAD:
        raise UploadRejectedError(RejectReason.TOO_LARGE)
    document_id = uuid.uuid7()
    try:
        upload = FileUpload(body, content_type)
        await upload.open()
        head, chunks = await _split_head(upload.chunks())
        kind = detect_kind(head)
        stored = await store_original(
            layout,
            document_id,
            kind,
            chunks,
            max_bytes=max_bytes,
            min_free_bytes=settings.storage_min_free_mb * MIB,
        )
    except MalformedUploadError:
        raise UploadRejectedError(RejectReason.MALFORMED) from None
    except UnsupportedFileTypeError:
        raise UploadRejectedError(RejectReason.UNSUPPORTED_TYPE) from None
    except FileTooLargeError:
        raise UploadRejectedError(RejectReason.TOO_LARGE) from None
    except StorageFullError:
        raise UploadRejectedError(RejectReason.STORAGE_FULL) from None

    try:
        existing = await _existing(db, principal.user_id, stored.sha256)
        if existing is not None:
            raise UploadRejectedError(RejectReason.DUPLICATE, existing)
        document = Document(
            id=document_id,
            owner_id=principal.user_id,
            kind=kind.value,
            state=DocumentState.RECEIVED.value,
            original_filename=sanitize_filename(upload.filename),
            sha256=stored.sha256,
            size_bytes=stored.size,
            source=(UploadSource.API if principal.auth_method == "api_key" else UploadSource.WEB),
            # Fixed before any AI processing can start (0.5.0, ADR-0014).
            privacy_class=await default_document_class(db),
            # From the authentication only (0.7.0, ADR-0019); NULL for web uploads.
            api_key_id=principal.api_key_id,
        )
        db.add(document)
        await record_event(
            db,
            action="document.upload",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="document",
            object_id=str(document_id),
            details={
                "file_kind": kind.value,
                "size_bytes": stored.size,
                "auth_method": principal.auth_method,
            },
        )
        try:
            # Automation rules that decide at upload may set the privacy class, before
            # anything can reach an AI (0.7.0, ADR-0019). Without autoflush, so the document
            # is still written once, in its final state, by the commit below.
            with db.no_autoflush:
                await automations.intake(db, document, now=now)
            # Same transaction: the document leaves RECEIVED and its processing job is
            # enqueued; both become visible together or not at all (ADR-0002).
            await start_processing(db, document, now=now)
            await db.commit()
        except IntegrityError:
            # A concurrent upload of the same content won the unique index.
            await db.rollback()
            existing = await _existing(db, principal.user_id, stored.sha256)
            if existing is None:
                raise
            raise UploadRejectedError(RejectReason.DUPLICATE, existing) from None
    except BaseException:
        await delete_document_files(layout, document_id)
        raise
    await db.refresh(document)
    return document


async def _existing(db: AsyncSession, owner_id: uuid.UUID, sha256: str) -> uuid.UUID | None:
    return await db.scalar(
        select(Document.id).where(
            Document.owner_id == owner_id,
            Document.sha256 == sha256,
            Document.purged_at.is_(None),  # purged documents are no duplicates (0.8.0)
        )
    )
