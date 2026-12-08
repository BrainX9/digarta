"""Default tag per Paperless-ngx instance (0.7.0, ADR-0020).

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "paperless_instances",
        sa.Column(
            "default_tag_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column(
        "paperless_instances", sa.Column("default_tag_name", sa.String(length=128), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("paperless_instances", "default_tag_name")
    op.drop_column("paperless_instances", "default_tag_enabled")
