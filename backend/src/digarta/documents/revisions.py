"""Metadata revisions and revision-bound approval (ADR-0003, FR-42, FR-43, #28).

Every change creates a new immutable revision. An approval binds one revision to the
SHA-256 of the original, the user and the time; any later change invalidates it. All state
changes go through ``change_state``; the document row is locked for the whole operation.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.documents.metadata import FieldError, KnownMetadata, RevisionContent, validate
from digarta.documents.models import (
    DocumentApproval,
    DocumentRevision,
    InvalidationReason,
    RevisionSource,
)
from digarta.documents.service import change_state
from digarta.ingestion.models import Document, DocumentState
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.rules.learned import (
    ORIGIN_OF_SOURCE,
    provenance_after,
    record_correction,
    task_field_of,
)
from digarta.rules.provenance import Provenance
from digarta.storage.files import OriginalModifiedError, verify_original
from digarta.storage.layout import FileKind, StorageLayout

MAX_REVISIONS: Final = 500
EDITABLE_STATES: Final = frozenset(
    {DocumentState.READY_FOR_ANALYSIS, DocumentState.REVIEW_REQUIRED, DocumentState.APPROVED}
)


class RevisionError(Exception):
    """``reason``: wrong_state, revision_outdated, not_connected, metadata_unavailable,
    too_many_revisions, original_modified, metadata_changed or conflict."""

    def __init__(self, reason: str, errors: list[FieldError] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.errors = errors or []


class InvalidMetadataError(Exception):
    def __init__(self, errors: list[FieldError]) -> None:
        super().__init__("invalid_metadata")
        self.errors = errors


@dataclass(frozen=True)
class SavedRevision:
    document: Document
    revision: DocumentRevision
    created: bool


async def _locked_document(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID
) -> Document:
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.owner_id == principal.user_id)
        # FOR NO KEY UPDATE: serialises writers of this document, foreign key checks still pass.
        .with_for_update(key_share=True)
    )
    if document is None:
        raise ObjectNotFoundError
    return document


async def known_metadata(
    db: AsyncSession, user_id: uuid.UUID, instance_id: uuid.UUID
) -> KnownMetadata:
    """The IDs the user's own connection to the instance may use (metadata cache, #27)."""
    connection = await db.scalar(
        select(PaperlessConnection).where(
            PaperlessConnection.user_id == user_id,
            PaperlessConnection.instance_id == instance_id,
        )
    )
    if connection is None:
        raise RevisionError("not_connected")
    if connection.metadata_refreshed_at is None:
        raise RevisionError("metadata_unavailable")
    rows = await db.execute(
        select(
            PaperlessMetadata.kind, PaperlessMetadata.paperless_id, PaperlessMetadata.details
        ).where(PaperlessMetadata.connection_id == connection.id)
    )
    return KnownMetadata.from_items((kind, pid, details) for kind, pid, details in rows.all())


async def _current(db: AsyncSession, document: Document) -> DocumentRevision | None:
    if document.revision_count == 0:
        return None
    result: DocumentRevision | None = await db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.number == document.revision_count,
        )
    )
    return result


async def _invalidate(
    db: AsyncSession,
    document: Document,
    reason: InvalidationReason,
    *,
    now: datetime,
    actor: uuid.UUID,
) -> None:
    """End the valid approval; an APPROVED document always has exactly one."""
    approval = (
        await db.execute(
            select(DocumentApproval).where(
                DocumentApproval.document_id == document.id,
                DocumentApproval.invalidated_at.is_(None),
            )
        )
    ).scalar_one()
    approval.invalidated_at = now
    approval.invalidation_reason = reason.value
    await record_event(
        db,
        action="document.approval.invalidate",
        outcome=Outcome.SUCCESS,
        actor_user_id=actor,
        object_type="document",
        object_id=str(document.id),
        details={"revision": approval.revision_number, "reason": reason.value},
    )
    document.approved_revision = None
    document.approved_at = None


async def _commit(db: AsyncSession, document: Document) -> None:
    try:
        await db.commit()
    except StaleDataError, IntegrityError:
        await db.rollback()
        raise RevisionError("conflict") from None
    await db.refresh(document)  # server-side updated_at


async def save_revision(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    content: RevisionContent,
    *,
    base_revision: int,
    now: datetime,
    source: RevisionSource = RevisionSource.MANUAL,
    provenance: Provenance | None = None,
    report: list[dict[str, object]] | None = None,
) -> SavedRevision:
    """Store ``content`` as the next revision (unless it equals the current one).

    ``base_revision`` is the revision the user edited; a newer one answers
    ``revision_outdated``. READY_FOR_ANALYSIS and APPROVED move to REVIEW_REQUIRED; an
    approval becomes invalid.
    """
    document = await _locked_document(db, principal, document_id)
    if DocumentState(document.state) not in EDITABLE_STATES:
        raise RevisionError("wrong_state")
    if base_revision != document.revision_count:
        raise RevisionError("revision_outdated")
    errors = validate(content, await known_metadata(db, principal.user_id, content.instance_id))
    if errors:
        raise InvalidMetadataError(errors)
    canonical = content.canonical()
    current = await _current(db, document)
    if current is not None and current.content == canonical:
        return SavedRevision(document=document, revision=current, created=False)
    if document.revision_count >= MAX_REVISIONS:
        raise RevisionError("too_many_revisions")

    if provenance is None:  # 0.7.0: what the user changed is "manual" (or "chat")
        same = (
            current if current is not None and current.instance_id == content.instance_id else None
        )
        provenance = provenance_after(same, canonical, ORIGIN_OF_SOURCE[source.value])
    revision = DocumentRevision(
        id=uuid.uuid7(),
        document_id=document.id,
        number=document.revision_count + 1,
        instance_id=content.instance_id,
        content=canonical,
        source=source.value,
        author_id=principal.user_id,
        created_at=now,
        provenance=provenance,
        report=report or None,
    )
    db.add(revision)
    document.revision_count = revision.number
    state = DocumentState(document.state)
    if state is DocumentState.APPROVED:
        await _invalidate(
            db, document, InvalidationReason.CHANGED, now=now, actor=principal.user_id
        )
    if state is not DocumentState.REVIEW_REQUIRED:
        change_state(document, DocumentState.REVIEW_REQUIRED, now=now)
    await record_event(
        db,
        action="document.revision.create",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="document",
        object_id=str(document.id),
        details={"revision": revision.number, "reason": source.value},
    )
    await _commit(db, document)
    return SavedRevision(document=document, revision=revision, created=True)


async def approve(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    revision_number: int,
    *,
    now: datetime,
    layout: StorageLayout,
) -> Document:
    """REVIEW_REQUIRED -> APPROVED for exactly the current revision and the stored file."""
    document = await _locked_document(db, principal, document_id)
    if document.state != DocumentState.REVIEW_REQUIRED:
        raise RevisionError("wrong_state")
    revision = await _current(db, document)
    if revision is None or revision_number != revision.number:
        raise RevisionError("revision_outdated")
    content = RevisionContent.model_validate(revision.content)
    errors = validate(content, await known_metadata(db, principal.user_id, content.instance_id))
    if errors:
        raise RevisionError("metadata_changed", errors)
    try:
        await verify_original(layout, document.id, FileKind(document.kind), document.sha256)
    except OriginalModifiedError:
        raise RevisionError("original_modified") from None

    # 0.7.0 (ADR-0018): what the user changed against the last suggestion (learning basis).
    known = await known_metadata(db, principal.user_id, content.instance_id)
    await record_correction(
        db, document, revision, known, await task_field_of(db, content.instance_id), now
    )
    db.add(
        DocumentApproval(
            id=uuid.uuid7(),
            document_id=document.id,
            revision_id=revision.id,
            revision_number=revision.number,
            sha256=document.sha256,
            approved_by=principal.user_id,
            approved_at=now,
        )
    )
    document.approved_revision = revision.number
    document.approved_at = now
    change_state(document, DocumentState.APPROVED, now=now)
    if principal.auth_method != "automation":  # 0.7.0: a waiting automatic export continues
        from digarta.rules import runner

        await runner.after_manual_approval(db, document.id)
    await record_event(
        db,
        action="document.approve",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="document",
        object_id=str(document.id),
        details={"revision": revision.number},
    )
    await _commit(db, document)
    return document


async def revoke_approval(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID, *, now: datetime
) -> Document:
    """APPROVED -> REVIEW_REQUIRED; the approval is kept as invalidated (``revoked``)."""
    document = await _locked_document(db, principal, document_id)
    if document.state != DocumentState.APPROVED:
        raise RevisionError("wrong_state")
    await _invalidate(db, document, InvalidationReason.REVOKED, now=now, actor=principal.user_id)
    change_state(document, DocumentState.REVIEW_REQUIRED, now=now)
    await _commit(db, document)
    return document


async def list_revisions(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID
) -> list[DocumentRevision]:
    """All revisions of one of the user's documents, newest first."""
    owned = await db.scalar(
        select(Document.id).where(
            Document.id == document_id, Document.owner_id == principal.user_id
        )
    )
    if owned is None:
        raise ObjectNotFoundError
    return list(
        await db.scalars(
            select(DocumentRevision)
            .where(DocumentRevision.document_id == document_id)
            .order_by(DocumentRevision.number.desc())
        )
    )
