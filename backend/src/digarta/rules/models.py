"""Tables of the rule engine (0.7.0, ADR-0018)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, Timestamps, UUIDPrimaryKey, Versioned


class LearnedRule(UUIDPrimaryKey, Timestamps, Versioned, Base):
    """A rule the user confirmed after a correction: personal, for one Paperless-ngx instance.

    ``conditions`` and ``consequences`` hold ``rules.model`` data (validated on every write and
    read). ``privacy_class`` comes from the document the rule was learned from (ADR-0014): the
    rule reaches an AI model only if the model may see that class.
    """

    __tablename__ = "learned_rules"
    __table_args__ = (
        UniqueConstraint("owner_id", "instance_id", "fingerprint"),
        CheckConstraint("privacy_class BETWEEN 1 AND 3", name="privacy_class_valid"),
        Index("ix_learned_rules_owner_instance", "owner_id", "instance_id"),
    )

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_instances.id", ondelete="CASCADE")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    privacy_class: Mapped[int] = mapped_column(SmallInteger)
    conditions: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    consequences: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    fingerprint: Mapped[str] = mapped_column(String(64))
    source_document_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    applied_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    last_applied_at: Mapped[datetime | None]


class RevisionCorrection(UUIDPrimaryKey, Base):
    """What the user changed between a suggestion and the approved revision (learning basis
    for a later stage). Only field names and Paperless-ngx IDs; free values are only marked as
    changed. Deleted with the document and by the retention purge."""

    __tablename__ = "revision_corrections"
    __table_args__ = (UniqueConstraint("document_id", "approved_revision"),)

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    instance_id: Mapped[uuid.UUID]
    suggested_revision: Mapped[int]
    suggestion_source: Mapped[str] = mapped_column(String(8))
    approved_revision: Mapped[int]
    changes: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    created_at: Mapped[datetime]


class AutomationRule(UUIDPrimaryKey, Timestamps, Versioned, Base):
    """An automation rule configured by its owner (0.7.0, ADR-0019); ``body`` holds
    ``rules.automation.AutomationBody`` data, validated on every write and read."""

    __tablename__ = "automation_rules"
    __table_args__ = (Index("ix_automation_rules_owner_position", "owner_id", "position"),)

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    body: Mapped[dict[str, object]] = mapped_column(JSONB)
    last_run_at: Mapped[datetime | None]
    last_status: Mapped[str | None] = mapped_column(String(32))


class AutomationRun(UUIDPrimaryKey, Base):
    """The one automation run of a document (unique: an upload is processed once). ``steps``
    is the execution log: step, status, time, rule and version, reason; never content or
    secrets."""

    __tablename__ = "automation_runs"
    __table_args__ = (UniqueConstraint("document_id"),)

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[str] = mapped_column(String(16))
    rules: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    steps: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]
