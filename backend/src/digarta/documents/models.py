"""Metadata revisions and approvals of documents (ADR-0003, #28).

Both tables are append-only (database triggers): a revision never changes, and an approval
only gets ``invalidated_at`` once. Rows disappear only together with their document.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, UUIDPrimaryKey


class RevisionSource(StrEnum):
    MANUAL = "manual"
    AI = "ai"  # M5
    CHAT = "chat"  # M6
    RULES = "rules"  # 0.7.0: suggestion from learned rules only, without AI


class InvalidationReason(StrEnum):
    CHANGED = "changed"  # a new revision was saved
    REVOKED = "revoked"  # the user withdrew the approval


class DocumentRevision(UUIDPrimaryKey, Base):
    __tablename__ = "document_revisions"
    __table_args__ = (
        UniqueConstraint("document_id", "number"),
        CheckConstraint("number >= 1", name="number_positive"),
        CheckConstraint("source IN ('manual', 'ai', 'chat', 'rules')", name="source_valid"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    number: Mapped[int]
    # No foreign key: the history stays intact when an admin removes the instance later.
    instance_id: Mapped[uuid.UUID]
    content: Mapped[dict[str, object]] = mapped_column(JSONB)
    source: Mapped[str] = mapped_column(String(8))
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime]
    # AI suggestions (#32): the model used (no foreign key: history survives its removal) and
    # what was dropped or shortened, as [{"field": ..., "code": ...}].
    model_id: Mapped[uuid.UUID | None]
    # Whether the suggestion's provider was external when it was made (FR-32, #33).
    ai_external: Mapped[bool | None]
    report: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB)
    # 0.7.0 (ADR-0018): origin of each value, e.g. {"correspondent": {"source": "rule",
    # "rules": [...]}}; written once with the revision. NULL for older revisions.
    provenance: Mapped[dict[str, dict[str, object]] | None] = mapped_column(JSONB)


class DocumentApproval(UUIDPrimaryKey, Base):
    """Approval of exactly one revision of exactly one file content (ADR-0003, FR-43)."""

    __tablename__ = "document_approvals"
    __table_args__ = (
        CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_hex"),
        CheckConstraint(
            "(invalidated_at IS NULL) = (invalidation_reason IS NULL)",
            name="invalidation_consistent",
        ),
        CheckConstraint(
            "invalidation_reason IN ('changed', 'revoked')", name="invalidation_reason_valid"
        ),
        # At most one valid approval per document.
        Index(
            "uq_document_approvals_valid",
            "document_id",
            unique=True,
            postgresql_where=text("invalidated_at IS NULL"),
        ),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    revision_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("document_revisions.id", ondelete="CASCADE")
    )
    revision_number: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    approved_at: Mapped[datetime]
    invalidated_at: Mapped[datetime | None]
    invalidation_reason: Mapped[str | None] = mapped_column(String(8))


class ExportStatus(StrEnum):
    UPLOADING = "uploading"  # recorded before the upload: the outcome may be unknown
    UPLOADED = "uploaded"  # Paperless-ngx returned a task ID
    RECONCILING = "reconciling"  # outcome unclear: check before any new upload
    COMPLETED = "completed"
    FAILED = "failed"


class ExportResult(StrEnum):
    CREATED = "created"  # Paperless-ngx consumed this upload
    ALREADY_PRESENT = "already_present"  # Paperless-ngx reported a duplicate
    FOUND_BY_CHECKSUM = "found_by_checksum"  # found during reconciliation


class DocumentExport(UUIDPrimaryKey, Base):
    """One attempt to transfer an approved revision to Paperless-ngx (ADR-0007, #29).

    Written before the upload, so a crash in between is recognised and reconciled instead of
    uploading twice.
    """

    __tablename__ = "document_exports"
    __table_args__ = (
        CheckConstraint(
            "status IN ('uploading', 'uploaded', 'reconciling', 'completed', 'failed')",
            name="status_valid",
        ),
        CheckConstraint(
            "result IS NULL OR result IN ('created', 'already_present', 'found_by_checksum')",
            name="result_valid",
        ),
        CheckConstraint("(status = 'completed') = (result IS NOT NULL)", name="result_complete"),
        CheckConstraint("paperless_document_id > 0", name="paperless_document_id_positive"),
        CheckConstraint("upload_sha256 ~ '^[0-9a-f]{64}$'", name="upload_sha256_hex"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    approval_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("document_approvals.id", ondelete="CASCADE")
    )
    instance_id: Mapped[uuid.UUID]
    # SHA-256 of the uploaded file: the original PDF, or the body PDF of an e-mail. Paperless-ngx
    # 3.x stores the same checksum, so reconciliation searches for it.
    upload_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    task_id: Mapped[str | None] = mapped_column(String(64))
    paperless_document_id: Mapped[int | None] = mapped_column(BigInteger)
    result: Mapped[str | None] = mapped_column(String(24))
    error_code: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime]
    uploaded_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class ChatRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"


class DocumentChatMessage(UUIDPrimaryKey, Base):
    """One turn of the metadata chat of a document (FR-35, #35); visible to its owner only.

    An assistant message may carry a ``proposal`` (the changed metadata, validated); only
    "apply" turns it into a revision. Rows disappear together with their document.
    """

    __tablename__ = "document_chat_messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant')", name="role_valid"),
        Index("ix_document_chat_messages_document", "document_id", "created_at"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[str]
    created_at: Mapped[datetime]
    # Assistant messages: model (no foreign key, like revisions), whether it was external,
    # the instance whose metadata was used, the revision the proposal was made against,
    # the proposal, what was dropped, an error code, and the revision made by "apply".
    model_id: Mapped[uuid.UUID | None]
    ai_external: Mapped[bool | None]
    instance_id: Mapped[uuid.UUID | None]
    base_revision: Mapped[int | None]
    proposal: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    report: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(64))
    applied_revision: Mapped[int | None]
    # The owner declined the proposal (0.8.0); it can no longer be applied.
    rejected_at: Mapped[datetime | None]


class DocumentChatLock(Base):
    """At most one chat turn runs per document; a stale lock expires (#35)."""

    __tablename__ = "document_chat_locks"

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    started_at: Mapped[datetime]
