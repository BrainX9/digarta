"""Documents (FR-12) and per-user upload throttling."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, Timestamps, UUIDPrimaryKey, Versioned
from digarta.core.throttle import ThrottleRow
from digarta.storage.layout import FileKind


class DocumentState(StrEnum):
    """All states of ADR-0003; transitions follow with the state machine (#20)."""

    RECEIVED = "RECEIVED"
    OCR_PENDING = "OCR_PENDING"
    OCR_PROCESSING = "OCR_PROCESSING"
    READY_FOR_ANALYSIS = "READY_FOR_ANALYSIS"
    AI_PROCESSING = "AI_PROCESSING"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    APPROVED = "APPROVED"
    EXPORTING = "EXPORTING"
    EXPORT_VERIFYING = "EXPORT_VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    RECONCILING = "RECONCILING"
    DISCARDED = "DISCARDED"


class UploadSource(StrEnum):
    WEB = "web"
    API = "api"
    EMAIL = "email"  # a PDF attachment taken over from an e-mail document (ADR-0010)


def _in(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class Document(UUIDPrimaryKey, Timestamps, Versioned, Base):
    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(_in("state", DocumentState), name="state_valid"),
        CheckConstraint(_in("kind", FileKind), name="kind_valid"),
        CheckConstraint(_in("source", UploadSource), name="source_valid"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint("size_bytes > 0", name="size_positive"),
        CheckConstraint("failed_stage IN ('ocr', 'ai', 'export')", name="failed_stage_valid"),
        # Failure details exist exactly while the document is FAILED (ADR-0003).
        CheckConstraint(
            "(state = 'FAILED') = (failed_stage IS NOT NULL AND error_code IS NOT NULL)",
            name="failure_details",
        ),
        CheckConstraint("attempt >= 0", name="attempt_non_negative"),
        CheckConstraint("revision_count >= 0", name="revision_count_non_negative"),
        CheckConstraint("privacy_class BETWEEN 1 AND 3", name="privacy_class_valid"),
        CheckConstraint(
            "(approved_revision IS NULL) = (approved_at IS NULL)"
            " AND (approved_revision IS NULL OR approved_revision BETWEEN 1 AND revision_count)",
            name="approval_consistent",
        ),
        # Duplicate detection per user (FR-13), safe against concurrent uploads. Purged
        # documents no longer count: the same file can be uploaded again (0.8.0, ADR-0022).
        Index(
            "uq_documents_owner_sha256",
            "owner_id",
            "sha256",
            unique=True,
            postgresql_where=text("purged_at IS NULL"),
        ),
        # The personal queue: newest first per owner (keyset pagination over the UUIDv7 id).
        Index("ix_documents_owner_id_id", "owner_id", "id"),
    )

    # RESTRICT: a user with documents cannot be deleted silently (files would be orphaned).
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    kind: Mapped[str] = mapped_column(String(8))
    state: Mapped[str] = mapped_column(String(32), default=DocumentState.RECEIVED.value)
    # Display only: never used for paths, logs or audit entries.
    original_filename: Mapped[str | None] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(8))
    state_changed_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # Set while FAILED: the stage to retry (ocr, ai, export) and a user-facing error code.
    failed_stage: Mapped[str | None] = mapped_column(String(16))
    error_code: Mapped[str | None] = mapped_column(String(64))
    # Privacy class (0.5.0, ADR-0014): set at creation, changed only by the owner. Everything
    # derived from this document (text, revisions, chat) follows its current class.
    privacy_class: Mapped[int] = mapped_column(SmallInteger, default=1, server_default=text("1"))
    # 0.7.0 (ADR-0019): the API key an upload was authenticated with (from the authentication,
    # never from the request); NULL for web uploads and once the key is deleted.
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="SET NULL")
    )
    # Number of failures so far (FR-51 retries).
    attempt: Mapped[int] = mapped_column(default=0, server_default="0")
    # Metadata revisions (#28): number of the current revision (0: none yet) and the valid
    # approval. Kept in step with document_revisions / document_approvals by the service.
    revision_count: Mapped[int] = mapped_column(default=0, server_default="0")
    approved_revision: Mapped[int | None]
    approved_at: Mapped[datetime | None]
    # Export (#29): the Paperless-ngx document and how it was found (created, already_present,
    # found_by_checksum); the attempts are in document_exports.
    paperless_document_id: Mapped[int | None] = mapped_column(BigInteger)
    export_result: Mapped[str | None] = mapped_column(String(24))
    # The e-mail a document was taken from (ADR-0010); same owner, enforced by the service.
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="RESTRICT"), index=True
    )
    # Retention (FR-54, #40): when the content was deleted; only a minimal record remains.
    purged_at: Mapped[datetime | None]


class UploadThrottle(ThrottleRow, Base):
    """Upload attempts per user in a fixed window."""

    __tablename__ = "upload_throttle"


class EmailAttachment(Base):
    """An attachment found in an e-mail document; PDFs can become child documents."""

    __tablename__ = "email_attachments"
    __table_args__ = (
        UniqueConstraint("document_id", "position"),
        CheckConstraint("position >= 1", name="position_positive"),
        CheckConstraint("size_bytes >= 0", name="size_non_negative"),
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int]
    # Display only, like ``Document.original_filename``.
    filename: Mapped[str | None] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(127))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    supported: Mapped[bool]
    child_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
