"""Index for the personal document queue.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_documents_owner_id_id", "documents", ["owner_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_documents_owner_id_id", table_name="documents")
