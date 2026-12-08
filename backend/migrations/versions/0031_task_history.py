"""Task records and task history (0.7.0, ADR-0021).

Existing tasks are taken over without inventing times:

- open tasks from the invoice/task cache (task field true): status open, ``flagged_at`` NULL
  (not known);
- tasks completed with DIGARTA since 0.6.0, from the audit log (``task.complete``): status done
  with the real time, plus one "done" event of origin ``import``. Their title is not known yet
  (NULL) and is filled in when the task is shown or synced again.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-08
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

IMPORT_OPEN = """
INSERT INTO task_records (connection_id, paperless_id, status, title, correspondent_id,
                          document_type_id, created, flagged_at, done_at, updated_at)
SELECT d.connection_id, d.paperless_id, 'open', d.title, d.correspondent_id,
       d.document_type_id, d.created, NULL, NULL, now()
FROM invoice_documents d
JOIN paperless_connections c ON c.id = d.connection_id
JOIN invoice_settings s ON s.instance_id = c.instance_id
WHERE s.task_field_id IS NOT NULL
  AND d.custom_fields @> jsonb_build_array(
        jsonb_build_object('field', s.task_field_id, 'value', true))
ON CONFLICT DO NOTHING
"""

# Audit object IDs look like "<instance uuid>:<paperless id>"; the actor's connection to that
# instance is the task's owner. The latest completion per task wins.
IMPORT_DONE = """
WITH completed AS (
SELECT DISTINCT ON (c.id, split_part(a.object_id, ':', 2)::bigint)
       c.id AS connection_id,
       split_part(a.object_id, ':', 2)::bigint AS paperless_id,
       a.occurred_at, a.actor_user_id
FROM audit_log a
JOIN paperless_connections c
  ON c.user_id = a.actor_user_id
 AND c.instance_id::text = split_part(a.object_id, ':', 1)
WHERE a.action = 'task.complete' AND a.outcome = 'success'
  AND a.object_id ~ '^[0-9a-f-]{36}:[0-9]+$'
ORDER BY c.id, split_part(a.object_id, ':', 2)::bigint, a.occurred_at DESC
)
INSERT INTO task_records (connection_id, paperless_id, status, done_at, updated_at)
SELECT connection_id, paperless_id, 'done', occurred_at, now() FROM completed
ON CONFLICT DO NOTHING
"""

IMPORT_EVENTS = """
WITH completed AS (
SELECT DISTINCT ON (c.id, split_part(a.object_id, ':', 2)::bigint)
       c.id AS connection_id,
       split_part(a.object_id, ':', 2)::bigint AS paperless_id,
       a.occurred_at, a.actor_user_id
FROM audit_log a
JOIN paperless_connections c
  ON c.user_id = a.actor_user_id
 AND c.instance_id::text = split_part(a.object_id, ':', 1)
WHERE a.action = 'task.complete' AND a.outcome = 'success'
  AND a.object_id ~ '^[0-9a-f-]{36}:[0-9]+$'
ORDER BY c.id, split_part(a.object_id, ':', 2)::bigint, a.occurred_at DESC
)
INSERT INTO task_events (connection_id, paperless_id, event, outcome, origin,
                         actor_user_id, fields, created_at)
SELECT connection_id, paperless_id, 'done', 'success', 'import', actor_user_id,
       '[]'::jsonb, occurred_at
FROM completed
"""


def upgrade() -> None:
    op.create_table(
        "task_records",
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("paperless_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=8), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=True),
        sa.Column("correspondent_id", sa.BigInteger(), nullable=True),
        sa.Column("document_type_id", sa.BigInteger(), nullable=True),
        sa.Column("created", sa.Date(), nullable=True),
        sa.Column("flagged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('open', 'done')", name=op.f("ck_task_records_status_valid")),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["paperless_connections.id"],
            name=op.f("fk_task_records_connection_id_paperless_connections"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("connection_id", "paperless_id", name=op.f("pk_task_records")),
    )
    op.create_index(
        "ix_task_records_connection_status", "task_records", ["connection_id", "status"]
    )
    op.create_table(
        "task_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("connection_id", sa.Uuid(), nullable=False),
        sa.Column("paperless_id", sa.BigInteger(), nullable=False),
        sa.Column("event", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=8), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "event IN ('flagged', 'edited', 'due_changed', 'done', 'reopened', 'removed')",
            name=op.f("ck_task_events_event_valid"),
        ),
        sa.CheckConstraint(
            "outcome IN ('success', 'failure')", name=op.f("ck_task_events_outcome_valid")
        ),
        sa.CheckConstraint(
            "origin IN ('digarta', 'paperless', 'import')",
            name=op.f("ck_task_events_origin_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["connection_id"],
            ["paperless_connections.id"],
            name=op.f("fk_task_events_connection_id_paperless_connections"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name=op.f("fk_task_events_actor_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_task_events")),
    )
    op.create_index(
        "ix_task_events_task", "task_events", ["connection_id", "paperless_id", "created_at"]
    )
    op.execute(IMPORT_OPEN)
    op.execute(IMPORT_DONE)
    op.execute(IMPORT_EVENTS)


def downgrade() -> None:
    op.drop_index("ix_task_events_task", table_name="task_events")
    op.drop_table("task_events")
    op.drop_index("ix_task_records_connection_status", table_name="task_records")
    op.drop_table("task_records")
