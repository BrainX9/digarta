"""Paperless-ngx instances, per-user connections and check throttling (ADR-0011, #26).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column[sa.DateTime]]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "paperless_instances",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False),
        *_timestamps(),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 64", name=op.f("ck_paperless_instances_name_length")
        ),
        sa.CheckConstraint(
            "base_url ~ '^https?://'", name=op.f("ck_paperless_instances_base_url_scheme")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paperless_instances")),
        sa.UniqueConstraint("name", name=op.f("uq_paperless_instances_name")),
    )
    op.create_table(
        "paperless_connections",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("token_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("key_id", sa.String(16), nullable=False),
        sa.Column("paperless_username", sa.String(150), nullable=True),
        sa.Column("paperless_version", sa.String(32), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(32), nullable=True),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_paperless_connections_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["instance_id"],
            ["paperless_instances.id"],
            name=op.f("fk_paperless_connections_instance_id_paperless_instances"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_paperless_connections")),
        sa.UniqueConstraint(
            "user_id", "instance_id", name=op.f("uq_paperless_connections_user_id")
        ),
    )
    op.create_index(op.f("ix_paperless_connections_user_id"), "paperless_connections", ["user_id"])
    op.create_index(
        op.f("ix_paperless_connections_instance_id"), "paperless_connections", ["instance_id"]
    )
    op.create_table(
        "paperless_check_throttle",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_paperless_check_throttle_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_paperless_check_throttle")),
    )


def downgrade() -> None:
    op.drop_table("paperless_check_throttle")
    op.drop_table("paperless_connections")
    op.drop_table("paperless_instances")
