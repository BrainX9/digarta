"""Invoice cache per Paperless-ngx connection and its sync state (FR-58, ADR-0013).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "invoice_documents",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("paperless_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("correspondent_id", sa.BigInteger(), nullable=True),
        sa.Column("document_type_id", sa.BigInteger(), nullable=True),
        sa.Column("created", sa.Date(), nullable=True),
        sa.Column("modified", sa.DateTime(timezone=True), nullable=True),
        sa.Column("custom_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["paperless_connections.id"],
            name=op.f("fk_invoice_documents_connection_id_paperless_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("connection_id", "paperless_id", name=op.f("pk_invoice_documents")),
    )
    op.create_table(
        "invoice_syncs",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["paperless_connections.id"],
            name=op.f("fk_invoice_syncs_connection_id_paperless_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("connection_id", name=op.f("pk_invoice_syncs")),
    )


def downgrade() -> None:
    op.drop_table("invoice_syncs")
    op.drop_table("invoice_documents")
