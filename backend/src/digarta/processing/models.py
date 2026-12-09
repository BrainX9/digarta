"""Extracted text per page (ADR-0009: the basis for later chunking without re-running OCR)."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base


class TextSource(StrEnum):
    NATIVE = "native"  # text layer of the PDF
    OCR = "ocr"  # recognised by Tesseract


class DocumentText(Base):
    __tablename__ = "document_texts"
    __table_args__ = (
        UniqueConstraint("document_id", "page"),
        CheckConstraint("page >= 1", name="page_positive"),
        CheckConstraint("source IN ('native', 'ocr')", name="source_valid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    page: Mapped[int]
    source: Mapped[str] = mapped_column(String(8))
    # OCR languages (for example ``deu+eng``); NULL for native text.
    language: Mapped[str | None] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    # Hash of tool versions and settings, so text can be re-extracted selectively later.
    extraction_version: Mapped[str] = mapped_column(String(16))


class OcrRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    PARTIAL = "partial"  # some pages recognised; their text is kept
    FAILED = "failed"
    REFUSED = "refused"  # the privacy policy or the model's state forbade sending anything


class DocumentOcrPage(Base):
    """Text of one page recognised by an OCR model (0.8.0, ADR-0023). It takes precedence
    over the page's native or Tesseract text in ``document_texts``, which stays unchanged.
    A new run replaces the page's earlier model text."""

    __tablename__ = "document_ocr_pages"
    __table_args__ = (CheckConstraint("page >= 1", name="page_positive"),)

    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    page: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_models.id", ondelete="SET NULL")
    )
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]


class OcrRun(Base):
    """One request to recognise a document's text with an OCR model, manual or automatic."""

    __tablename__ = "ocr_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'done', 'partial', 'failed', 'refused')",
            name="status_valid",
        ),
        CheckConstraint("scope IN ('missing', 'all')", name="scope_valid"),
        CheckConstraint("origin IN ('manual', 'automation')", name="origin_valid"),
        Index("ix_ocr_runs_document", "document_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ai_models.id", ondelete="SET NULL")
    )
    requested_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    scope: Mapped[str] = mapped_column(String(8))
    origin: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(8))
    error_code: Mapped[str | None] = mapped_column(String(64))
    pages_total: Mapped[int] = mapped_column(default=0)
    pages_done: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
