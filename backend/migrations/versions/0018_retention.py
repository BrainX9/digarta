"""Retention (FR-54, #40): purge marker and purge-only deletes of revisions and approvals.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Besides the cascade from a deleted document, the retention job may delete rows: it sets
# ``SET LOCAL digarta.purge = 'on'`` in its own transaction. Everything else stays refused.
_PURGE = "current_setting('digarta.purge', true) = 'on'"
_NO_PURGE = "false"  # downgrade: the guards of migration 0012
_REVISIONS_GUARD = """
CREATE OR REPLACE FUNCTION document_revisions_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' AND (pg_trigger_depth() > 1 OR {purge}) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION 'document_revisions is append-only' USING ERRCODE = 'insufficient_privilege';
END;
$$
"""
_APPROVALS_GUARD = """
CREATE OR REPLACE FUNCTION document_approvals_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF pg_trigger_depth() > 1 OR {purge} THEN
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
    op.add_column("documents", sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(_REVISIONS_GUARD.replace("{purge}", _PURGE))
    op.execute(_APPROVALS_GUARD.replace("{purge}", _PURGE))


def downgrade() -> None:
    op.execute(_REVISIONS_GUARD.replace("{purge}", _NO_PURGE))
    op.execute(_APPROVALS_GUARD.replace("{purge}", _NO_PURGE))
    op.drop_column("documents", "purged_at")
