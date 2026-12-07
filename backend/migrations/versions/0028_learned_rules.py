"""Learned rules, provenance per field and the learning basis (0.7.0, ADR-0018).

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-07
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "learned_rules",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("privacy_class", sa.SmallInteger(), nullable=False),
        sa.Column("conditions", JSON, nullable=False),
        sa.Column("consequences", JSON, nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("source_document_id", sa.Uuid(), nullable=True),
        sa.Column("applied_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("last_applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "privacy_class BETWEEN 1 AND 3", name=op.f("ck_learned_rules_privacy_class_valid")
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_learned_rules_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["instance_id"],
            ["paperless_instances.id"],
            name=op.f("fk_learned_rules_instance_id_paperless_instances"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_document_id"],
            ["documents.id"],
            name=op.f("fk_learned_rules_source_document_id_documents"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_learned_rules")),
        sa.UniqueConstraint(
            "owner_id",
            "instance_id",
            "fingerprint",
            name=op.f("uq_learned_rules_owner_id"),
        ),
    )
    op.create_index("ix_learned_rules_owner_instance", "learned_rules", ["owner_id", "instance_id"])
    op.create_table(
        "revision_corrections",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("suggested_revision", sa.Integer(), nullable=False),
        sa.Column("suggestion_source", sa.String(length=8), nullable=False),
        sa.Column("approved_revision", sa.Integer(), nullable=False),
        sa.Column("changes", JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_revision_corrections_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_revision_corrections_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_revision_corrections")),
        sa.UniqueConstraint(
            "document_id",
            "approved_revision",
            name=op.f("uq_revision_corrections_document_id"),
        ),
    )
    op.add_column("document_revisions", sa.Column("provenance", JSON, nullable=True))
    op.drop_constraint(
        op.f("ck_document_revisions_source_valid"), "document_revisions", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_document_revisions_source_valid"),
        "document_revisions",
        "source IN ('manual', 'ai', 'chat', 'rules')",
    )


def downgrade() -> None:
    # Suggestions from rules become manual revisions (the source "rules" is unknown before).
    op.execute("ALTER TABLE document_revisions DISABLE TRIGGER document_revisions_guard")
    op.execute("UPDATE document_revisions SET source = 'manual' WHERE source = 'rules'")
    op.execute("ALTER TABLE document_revisions ENABLE TRIGGER document_revisions_guard")
    op.drop_constraint(
        op.f("ck_document_revisions_source_valid"), "document_revisions", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_document_revisions_source_valid"),
        "document_revisions",
        "source IN ('manual', 'ai', 'chat')",
    )
    op.drop_column("document_revisions", "provenance")
    op.drop_table("revision_corrections")
    op.drop_index("ix_learned_rules_owner_instance", table_name="learned_rules")
    op.drop_table("learned_rules")
