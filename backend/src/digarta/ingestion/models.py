"""Documents (FR-12) and per-user upload throttling."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, Timestamps, UUIDPrimaryKey, Versioned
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
        # Duplicate detection per user (FR-13), safe against concurrent uploads.
        Index("uq_documents_owner_sha256", "owner_id", "sha256", unique=True),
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


class UploadThrottle(Base):
    """Upload attempts per user in a fixed window."""

    __tablename__ = "upload_throttle"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    window_started_at: Mapped[datetime]
    attempts: Mapped[int]
