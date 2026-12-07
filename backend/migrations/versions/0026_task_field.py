"""The Paperless-ngx custom field that marks a document as a task, per instance (0.6.0).

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("invoice_settings", sa.Column("task_field_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("invoice_settings", "task_field_id")
