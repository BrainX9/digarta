"""Metadata revisions and approvals of documents (ADR-0003, #28).

Both tables are append-only (database triggers): a revision never changes, and an approval
only gets ``invalidated_at`` once. Rows disappear only together with their document.
"""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, UUIDPrimaryKey


class RevisionSource(StrEnum):
    MANUAL = "manual"
    AI = "ai"  # M5
    CHAT = "chat"  # M6


class InvalidationReason(StrEnum):
    CHANGED = "changed"  # a new revision was saved
    REVOKED = "revoked"  # the user withdrew the approval


class DocumentRevision(UUIDPrimaryKey, Base):
    __tablename__ = "document_revisions"
    __table_args__ = (
        UniqueConstraint("document_id", "number"),
        CheckConstraint("number >= 1", name="number_positive"),
        CheckConstraint("source IN ('manual', 'ai', 'chat')", name="source_valid"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    number: Mapped[int]
    # No foreign key: the history stays intact when an admin removes the instance later.
    instance_id: Mapped[uuid.UUID]
    content: Mapped[dict[str, object]] = mapped_column(JSONB)
    source: Mapped[str] = mapped_column(String(8))
    author_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    created_at: Mapped[datetime]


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
