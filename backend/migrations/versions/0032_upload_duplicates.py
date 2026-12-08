"""Purged documents are no duplicates (0.8.0, ADR-0022).

The unique index on (owner, SHA-256) becomes partial: after the retention purge the same
file can be uploaded again as a new document.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("uq_documents_owner_sha256", table_name="documents")
    op.create_index(
        "uq_documents_owner_sha256",
        "documents",
        ["owner_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("purged_at IS NULL"),
    )


def downgrade() -> None:
    # Fails if a file was uploaded again after a purge; remove one of the rows first.
    op.drop_index("uq_documents_owner_sha256", table_name="documents")
    op.create_index("uq_documents_owner_sha256", "documents", ["owner_id", "sha256"], unique=True)
