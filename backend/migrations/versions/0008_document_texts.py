"""Extracted text per page (ADR-0009, #21).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "document_texts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("language", sa.String(32), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("extraction_version", sa.String(16), nullable=False),
        sa.CheckConstraint("page >= 1", name=op.f("ck_document_texts_page_positive")),
        sa.CheckConstraint(
            "source IN ('native', 'ocr')", name=op.f("ck_document_texts_source_valid")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_document_texts_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_texts")),
        sa.UniqueConstraint("document_id", "page", name=op.f("uq_document_texts_document_id")),
    )
    op.create_index(op.f("ix_document_texts_document_id"), "document_texts", ["document_id"])


def downgrade() -> None:
    op.drop_table("document_texts")
