"""Invoice field: a boolean custom field that marks invoices besides their type (0.10.0).

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # NULL for every existing instance: invoices are recognised by type only, as before.
    op.add_column("invoice_settings", sa.Column("invoice_field_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("invoice_settings", "invoice_field_id")
