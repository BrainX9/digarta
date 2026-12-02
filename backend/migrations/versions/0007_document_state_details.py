"""State change time and failure details for documents (ADR-0003, #20).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column(
            "state_changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.add_column("documents", sa.Column("failed_stage", sa.String(16), nullable=True))
    op.add_column("documents", sa.Column("error_code", sa.String(64), nullable=True))
    op.add_column(
        "documents", sa.Column("attempt", sa.Integer(), server_default="0", nullable=False)
    )
    op.create_check_constraint(
        op.f("ck_documents_failed_stage_valid"),
        "documents",
        "failed_stage IN ('ocr', 'ai', 'export')",
    )
    op.create_check_constraint(
        op.f("ck_documents_failure_details"),
        "documents",
        "(state = 'FAILED') = (failed_stage IS NOT NULL AND error_code IS NOT NULL)",
    )
    op.create_check_constraint(
        op.f("ck_documents_attempt_non_negative"), "documents", "attempt >= 0"
    )
    # Documents uploaded before the state machine existed start processing now: the
    # reconciler enqueues their jobs.
    op.execute("UPDATE documents SET state = 'OCR_PENDING' WHERE state = 'RECEIVED'")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_documents_attempt_non_negative"), "documents", type_="check")
    op.drop_constraint(op.f("ck_documents_failure_details"), "documents", type_="check")
    op.drop_constraint(op.f("ck_documents_failed_stage_valid"), "documents", type_="check")
    # Before the state machine, every document stayed in RECEIVED.
    op.execute("UPDATE documents SET state = 'RECEIVED' WHERE state <> 'RECEIVED'")
    op.drop_column("documents", "attempt")
    op.drop_column("documents", "error_code")
    op.drop_column("documents", "failed_stage")
    op.drop_column("documents", "state_changed_at")
