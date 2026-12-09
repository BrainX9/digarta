"""OCR models (0.8.0, ADR-0023): model capabilities, model OCR text per page, OCR runs.

Existing models keep being used for text (``text_enabled`` true) and do no OCR until an admin
enables it. ``document_texts`` is unchanged: native and Tesseract text stay as they are.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "ai_models",
        sa.Column("text_enabled", sa.Boolean(), server_default="true", nullable=False),
    )
    op.add_column(
        "ai_models",
        sa.Column("ocr_enabled", sa.Boolean(), server_default="false", nullable=False),
    )
    op.create_table(
        "document_ocr_pages",
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("page", sa.Integer(), nullable=False),
        sa.Column("model_id", sa.Uuid(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("page >= 1", name=op.f("ck_document_ocr_pages_page_positive")),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_document_ocr_pages_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["ai_models.id"],
            name=op.f("fk_document_ocr_pages_model_id_ai_models"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("document_id", "page", name=op.f("pk_document_ocr_pages")),
    )
    op.create_table(
        "ocr_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("model_id", sa.Uuid(), nullable=True),
        sa.Column("requested_by", sa.Uuid(), nullable=True),
        sa.Column("scope", sa.String(length=8), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("pages_total", sa.Integer(), nullable=False),
        sa.Column("pages_done", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'partial', 'failed', 'refused')",
            name=op.f("ck_ocr_runs_status_valid"),
        ),
        sa.CheckConstraint("scope IN ('missing', 'all')", name=op.f("ck_ocr_runs_scope_valid")),
        sa.CheckConstraint(
            "origin IN ('manual', 'automation')", name=op.f("ck_ocr_runs_origin_valid")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_ocr_runs_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["ai_models.id"],
            name=op.f("fk_ocr_runs_model_id_ai_models"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name=op.f("fk_ocr_runs_requested_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ocr_runs")),
    )
    op.create_index("ix_ocr_runs_document", "ocr_runs", ["document_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_ocr_runs_document", table_name="ocr_runs")
    op.drop_table("ocr_runs")
    op.drop_table("document_ocr_pages")
    op.drop_column("ai_models", "ocr_enabled")
    op.drop_column("ai_models", "text_enabled")
