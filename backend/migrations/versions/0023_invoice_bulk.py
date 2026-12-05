"""Bulk status changes of invoices (0.4.0, ADR-0013).

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-05
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "invoice_bulk_operations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_invoice_bulk_operations_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invoice_bulk_operations")),
    )
    op.create_index(
        op.f("ix_invoice_bulk_operations_user_id"), "invoice_bulk_operations", ["user_id"]
    )
    op.create_table(
        "invoice_bulk_items",
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("paperless_id", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["invoice_bulk_operations.id"],
            name=op.f("fk_invoice_bulk_items_operation_id_invoice_bulk_operations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "operation_id", "instance_id", "paperless_id", name=op.f("pk_invoice_bulk_items")
        ),
    )


def downgrade() -> None:
    op.drop_table("invoice_bulk_items")
    op.drop_index(op.f("ix_invoice_bulk_operations_user_id"), table_name="invoice_bulk_operations")
    op.drop_table("invoice_bulk_operations")
