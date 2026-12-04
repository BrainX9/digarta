"""Invoice configuration per Paperless-ngx instance (FR-57, ADR-0013).

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-04
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "invoice_settings",
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("document_type_ids", postgresql.ARRAY(sa.Integer()), nullable=False),
        sa.Column("only_open", sa.Boolean(), nullable=False),
        sa.Column("paid_field_id", sa.Integer(), nullable=True),
        sa.Column("payment_method_field_id", sa.Integer(), nullable=True),
        sa.Column("amount_field_id", sa.Integer(), nullable=True),
        sa.Column("paid_on_field_id", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["instance_id"],
            ["paperless_instances.id"],
            name=op.f("fk_invoice_settings_instance_id_paperless_instances"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["users.id"],
            name=op.f("fk_invoice_settings_updated_by_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("instance_id", name=op.f("pk_invoice_settings")),
    )


def downgrade() -> None:
    op.drop_table("invoice_settings")
