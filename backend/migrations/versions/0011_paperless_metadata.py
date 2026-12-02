"""Paperless-ngx metadata cache per connection (FR-40, #27).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    "metadata_requested_at",
    "metadata_attempted_at",
    "metadata_refreshed_at",
)


def upgrade() -> None:
    for column in _COLUMNS:
        op.add_column(
            "paperless_connections",
            sa.Column(column, sa.DateTime(timezone=True), nullable=True),
        )
    op.add_column(
        "paperless_connections", sa.Column("metadata_error", sa.String(32), nullable=True)
    )
    op.create_table(
        "paperless_metadata",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("paperless_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "kind IN ('correspondent', 'document_type', 'tag', 'custom_field')",
            name=op.f("ck_paperless_metadata_kind_valid"),
        ),
        sa.CheckConstraint(
            "paperless_id > 0", name=op.f("ck_paperless_metadata_paperless_id_positive")
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["paperless_connections.id"],
            name=op.f("fk_paperless_metadata_connection_id_paperless_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paperless_metadata")),
        sa.UniqueConstraint(
            "connection_id",
            "kind",
            "paperless_id",
            name=op.f("uq_paperless_metadata_connection_id"),
        ),
    )


def downgrade() -> None:
    op.drop_table("paperless_metadata")
    op.drop_column("paperless_connections", "metadata_error")
    for column in reversed(_COLUMNS):
        op.drop_column("paperless_connections", column)
