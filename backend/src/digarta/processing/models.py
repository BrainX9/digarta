"""Extracted text per page (ADR-0009: the basis for later chunking without re-running OCR)."""

import uuid
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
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
