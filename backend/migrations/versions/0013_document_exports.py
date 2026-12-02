"""Export attempts to Paperless-ngx (ADR-0007, #29).

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("paperless_document_id", sa.BigInteger(), nullable=True))
    op.add_column("documents", sa.Column("export_result", sa.String(24), nullable=True))
    op.create_table(
        "document_exports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("approval_id", sa.Uuid(), nullable=False),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("upload_sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("task_id", sa.String(64), nullable=True),
        sa.Column("paperless_document_id", sa.BigInteger(), nullable=True),
        sa.Column("result", sa.String(24), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('uploading', 'uploaded', 'reconciling', 'completed', 'failed')",
            name=op.f("ck_document_exports_status_valid"),
        ),
        sa.CheckConstraint(
            "result IS NULL OR result IN ('created', 'already_present', 'found_by_checksum')",
            name=op.f("ck_document_exports_result_valid"),
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (result IS NOT NULL)",
            name=op.f("ck_document_exports_result_complete"),
        ),
        sa.CheckConstraint(
            "paperless_document_id > 0",
            name=op.f("ck_document_exports_paperless_document_id_positive"),
        ),
        sa.CheckConstraint(
            "upload_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_document_exports_upload_sha256_hex"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_document_exports_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["approval_id"],
            ["document_approvals.id"],
            name=op.f("fk_document_exports_approval_id_document_approvals"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_exports")),
    )
    op.create_index(op.f("ix_document_exports_document_id"), "document_exports", ["document_id"])


def downgrade() -> None:
    op.drop_table("document_exports")
    op.drop_column("documents", "export_result")
    op.drop_column("documents", "paperless_document_id")
