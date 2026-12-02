"""Metadata revisions and approvals of documents (ADR-0003, #28).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Rows may only disappear together with their document: the foreign key's cascade runs inside
# a trigger, so pg_trigger_depth() is greater than 1 there; a direct DELETE is refused.
_REVISIONS_GUARD = """
CREATE FUNCTION document_revisions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1 THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'document_revisions is append-only' USING ERRCODE = 'insufficient_privilege';
END;
$$
"""
_APPROVALS_GUARD = """
CREATE FUNCTION document_approvals_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF pg_trigger_depth() > 1 THEN
            RETURN OLD;
        END IF;
    ELSIF OLD.invalidated_at IS NULL AND NEW.invalidated_at IS NOT NULL
        AND NEW.id = OLD.id AND NEW.document_id = OLD.document_id
        AND NEW.revision_id = OLD.revision_id AND NEW.revision_number = OLD.revision_number
        AND NEW.sha256 = OLD.sha256 AND NEW.approved_by = OLD.approved_by
        AND NEW.approved_at = OLD.approved_at THEN
        RETURN NEW;  -- the only change: invalidating a valid approval once
    END IF;
    RAISE EXCEPTION 'document_approvals is append-only' USING ERRCODE = 'insufficient_privilege';
END;
$$
"""


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("revision_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("documents", sa.Column("approved_revision", sa.Integer(), nullable=True))
    op.add_column("documents", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_documents_revision_count_non_negative"), "documents", "revision_count >= 0"
    )
    op.create_check_constraint(
        op.f("ck_documents_approval_consistent"),
        "documents",
        "(approved_revision IS NULL) = (approved_at IS NULL)"
        " AND (approved_revision IS NULL OR approved_revision BETWEEN 1 AND revision_count)",
    )

    op.create_table(
        "document_revisions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("instance_id", sa.Uuid(), nullable=False),
        sa.Column("content", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("source", sa.String(8), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("number >= 1", name=op.f("ck_document_revisions_number_positive")),
        sa.CheckConstraint(
            "source IN ('manual', 'ai', 'chat')", name=op.f("ck_document_revisions_source_valid")
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_document_revisions_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
            name=op.f("fk_document_revisions_author_id_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_revisions")),
        sa.UniqueConstraint(
            "document_id", "number", name=op.f("uq_document_revisions_document_id")
        ),
    )
    op.create_table(
        "document_approvals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("revision_id", sa.Uuid(), nullable=False),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidation_reason", sa.String(8), nullable=True),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_document_approvals_sha256_hex")
        ),
        sa.CheckConstraint(
            "(invalidated_at IS NULL) = (invalidation_reason IS NULL)",
            name=op.f("ck_document_approvals_invalidation_consistent"),
        ),
        sa.CheckConstraint(
            "invalidation_reason IN ('changed', 'revoked')",
            name=op.f("ck_document_approvals_invalidation_reason_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name=op.f("fk_document_approvals_document_id_documents"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["revision_id"],
            ["document_revisions.id"],
            name=op.f("fk_document_approvals_revision_id_document_revisions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["approved_by"],
            ["users.id"],
            name=op.f("fk_document_approvals_approved_by_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_approvals")),
    )
    op.create_index(
        op.f("ix_document_approvals_document_id"), "document_approvals", ["document_id"]
    )
    op.create_index(
        "uq_document_approvals_valid",
        "document_approvals",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text("invalidated_at IS NULL"),
    )
    op.execute(_REVISIONS_GUARD)
    op.execute(
        "CREATE TRIGGER document_revisions_guard BEFORE UPDATE OR DELETE ON document_revisions"
        " FOR EACH ROW EXECUTE FUNCTION document_revisions_guard()"
    )
    op.execute(_APPROVALS_GUARD)
    op.execute(
        "CREATE TRIGGER document_approvals_guard BEFORE UPDATE OR DELETE ON document_approvals"
        " FOR EACH ROW EXECUTE FUNCTION document_approvals_guard()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER document_approvals_guard ON document_approvals")
    op.execute("DROP FUNCTION document_approvals_guard()")
    op.execute("DROP TRIGGER document_revisions_guard ON document_revisions")
    op.execute("DROP FUNCTION document_revisions_guard()")
    op.drop_table("document_approvals")
    op.drop_table("document_revisions")
    op.drop_constraint(op.f("ck_documents_approval_consistent"), "documents", type_="check")
    op.drop_constraint(op.f("ck_documents_revision_count_non_negative"), "documents", type_="check")
    op.drop_column("documents", "approved_at")
    op.drop_column("documents", "approved_revision")
    op.drop_column("documents", "revision_count")
