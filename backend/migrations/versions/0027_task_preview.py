"""Preview in the task detail view: Paperless-ngx thumbnail or link only (0.6.5, ADR-0017).

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "system_settings",
        sa.Column(
            "task_preview", sa.String(16), server_default=sa.text("'thumbnail'"), nullable=False
        ),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_task_preview_valid"),
        "system_settings",
        "task_preview IN ('thumbnail', 'link')",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_system_settings_task_preview_valid"), "system_settings", type_="check"
    )
    op.drop_column("system_settings", "task_preview")
