"""Invoice configuration per Paperless-ngx instance (FR-57, ADR-0013)."""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base


class InvoiceSettings(Base):
    """Set by admins; the IDs are Paperless-ngx IDs of exactly this instance."""

    __tablename__ = "invoice_settings"

    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_instances.id", ondelete="CASCADE"), primary_key=True
    )
    document_type_ids: Mapped[list[int]] = mapped_column(ARRAY(Integer), default=list)
    only_open: Mapped[bool] = mapped_column(Boolean, default=True)
    paid_field_id: Mapped[int | None]
    payment_method_field_id: Mapped[int | None]
    amount_field_id: Mapped[int | None]
    paid_on_field_id: Mapped[int | None]
    due_on_field_id: Mapped[int | None]
    # Boolean field: true marks a document as a task (0.6.0, ADR-0015).
    task_field_id: Mapped[int | None]
    # Boolean field: true marks a document as an invoice besides its type (0.10.0, ADR-0025).
    invoice_field_id: Mapped[int | None]
    updated_at: Mapped[datetime | None]
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )


class InvoiceDocument(Base):
    """A cached Paperless-ngx document of an invoice type, as one connection sees it (FR-58).

    Replaced as a whole by every sync of that connection; values are validated on the way in.
    """

    __tablename__ = "invoice_documents"

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_connections.id", ondelete="CASCADE"), primary_key=True
    )
    paperless_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    correspondent_id: Mapped[int | None] = mapped_column(BigInteger)
    document_type_id: Mapped[int | None] = mapped_column(BigInteger)
    created: Mapped[date | None] = mapped_column(Date)
    modified: Mapped[datetime | None]
    # [{"field": id, "value": ...}] exactly as validated from Paperless-ngx.
    custom_fields: Mapped[list[dict[str, object]]] = mapped_column(JSONB, default=list)


class InvoiceSync(Base):
    """Sync state of a connection's invoice cache."""

    __tablename__ = "invoice_syncs"

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_connections.id", ondelete="CASCADE"), primary_key=True
    )
    requested_at: Mapped[datetime | None]
    synced_at: Mapped[datetime | None]
    error_code: Mapped[str | None] = mapped_column(String(64))
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)


class InvoiceBulkOperation(Base):
    """A confirmed bulk status change (0.4.0): the frozen list lives in ``InvoiceBulkItem``."""

    __tablename__ = "invoice_bulk_operations"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    action: Mapped[str] = mapped_column(String(16))  # paid | open
    created_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]


class InvoiceBulkItem(Base):
    """One invoice of an operation; ``outcome`` is pending, updated, unchanged or failed."""

    __tablename__ = "invoice_bulk_items"

    operation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("invoice_bulk_operations.id", ondelete="CASCADE"), primary_key=True
    )
    instance_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    paperless_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    outcome: Mapped[str] = mapped_column(String(16), default="pending")
    error_code: Mapped[str | None] = mapped_column(String(64))


class TaskRecord(Base):
    """A document the user had as a task (0.7.0, ADR-0021). The task field in Paperless-ngx
    stays the truth for "open"; this record keeps tasks that were done, which the cache drops.
    ``title`` etc. are a snapshot for the list (NULL for tasks imported from the audit log)."""

    __tablename__ = "task_records"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'done')", name="status_valid"),
        Index("ix_task_records_connection_status", "connection_id", "status"),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_connections.id", ondelete="CASCADE"), primary_key=True
    )
    paperless_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = mapped_column(String(8))
    title: Mapped[str | None] = mapped_column(String(255))
    correspondent_id: Mapped[int | None] = mapped_column(BigInteger)
    document_type_id: Mapped[int | None] = mapped_column(BigInteger)
    created: Mapped[date | None] = mapped_column(Date)
    flagged_at: Mapped[datetime | None]  # NULL: not known (from before 0.7.0)
    done_at: Mapped[datetime | None]
    updated_at: Mapped[datetime]


class TaskEvent(Base):
    """One change of a task: what happened, when, by whom, whether it worked. Field names
    only, never values, notes or document content."""

    __tablename__ = "task_events"
    __table_args__ = (
        CheckConstraint(
            "event IN ('flagged', 'edited', 'due_changed', 'done', 'reopened', 'removed')",
            name="event_valid",
        ),
        CheckConstraint("outcome IN ('success', 'failure')", name="outcome_valid"),
        CheckConstraint("origin IN ('digarta', 'paperless', 'import')", name="origin_valid"),
        Index("ix_task_events_task", "connection_id", "paperless_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_connections.id", ondelete="CASCADE")
    )
    paperless_id: Mapped[int] = mapped_column(BigInteger)
    event: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str] = mapped_column(String(8))
    origin: Mapped[str] = mapped_column(String(16))
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    fields: Mapped[list[str]] = mapped_column(JSONB, default=list)
    error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime]
