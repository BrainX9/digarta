"""Invoice field role "due date" (0.3.0, ADR-0013).

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoice_settings", sa.Column("due_on_field_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("invoice_settings", "due_on_field_id")
