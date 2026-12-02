"""E-mail attachments and parent documents (ADR-0010, #22).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("parent_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_documents_parent_id_documents"),
        "documents",
        "documents",
        ["parent_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(op.f("ix_documents_parent_id"), "documents", ["parent_id"])
    op.drop_constraint(op.f("ck_documents_source_valid"), "documents", type_="check")
    op.create_check_constraint(
        op.f("ck_documents_source_valid"), "documents", "source IN ('web', 'api', 'email')"
    )

    op.create_table(
        "email_attachments",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(255), nullable=True),
        sa.Column("content_type", sa.String(127), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("supported", sa.Boolean(), nullable=False),
        sa.Column("child_document_id", sa.Uuid(), nullable=True),
        sa.CheckConstraint("position >= 1", name=op.f("ck_email_attachments_position_positive")),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_email_attachments_size_non_negative")),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_email_attachments_sha256_hex")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_email_attachments_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["child_document_id"],
            ["documents.id"],
            name=op.f("fk_email_attachments_child_document_id_documents"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_email_attachments")),
        sa.UniqueConstraint(
            "document_id", "position", name=op.f("uq_email_attachments_document_id")
        ),
    )
    op.create_index(op.f("ix_email_attachments_document_id"), "email_attachments", ["document_id"])


def downgrade() -> None:
    op.drop_table("email_attachments")
    op.execute("UPDATE documents SET source = 'web' WHERE source = 'email'")
    op.drop_constraint(op.f("ck_documents_source_valid"), "documents", type_="check")
    op.create_check_constraint(
        op.f("ck_documents_source_valid"), "documents", "source IN ('web', 'api')"
    )
    op.drop_index(op.f("ix_documents_parent_id"), table_name="documents")
    op.drop_constraint(op.f("fk_documents_parent_id_documents"), "documents", type_="foreignkey")
    op.drop_column("documents", "parent_id")
