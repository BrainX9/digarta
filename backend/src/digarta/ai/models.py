"""AI providers and models, managed by admins (ADR-0008, #30, #31)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    LargeBinary,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, Timestamps, UUIDPrimaryKey, Versioned


class AIProviderRecord(UUIDPrimaryKey, Timestamps, Versioned, Base):
    """A provider endpoint. Its API key is encrypted (ADR-0005) and bound to this row."""

    __tablename__ = "ai_providers"
    __table_args__ = (
        CheckConstraint("kind IN ('openai_compatible', 'ollama')", name="kind_valid"),
        CheckConstraint("char_length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint("base_url ~ '^https?://'", name="base_url_scheme"),
        CheckConstraint("(api_key_ciphertext IS NULL) = (key_id IS NULL)", name="api_key_complete"),
    )

    name: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(24))
    base_url: Mapped[str] = mapped_column(String(512))
    # Data leaves the house: labelled in the UI, audited, covered by the kill switch (#33).
    external: Mapped[bool] = mapped_column(Boolean)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    api_key_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_id: Mapped[str | None] = mapped_column(String(16))


class AIModel(UUIDPrimaryKey, Timestamps, Base):
    """A model of a provider with its limits; users choose among enabled models (FR-30)."""

    __tablename__ = "ai_models"
    __table_args__ = (
        UniqueConstraint("provider_id", "name"),
        CheckConstraint("structured_output IN ('json_schema', 'json_object')", name="output_valid"),
        CheckConstraint("context_tokens BETWEEN 512 AND 2000000", name="context_range"),
        CheckConstraint("max_output_tokens BETWEEN 16 AND 65536", name="output_range"),
        CheckConstraint("max_output_tokens < context_tokens", name="output_below_context"),
        CheckConstraint("timeout_seconds BETWEEN 5 AND 600", name="timeout_range"),
        CheckConstraint("privacy_class BETWEEN 1 AND 3", name="privacy_class_valid"),
    )

    provider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("ai_providers.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    display_name: Mapped[str] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    structured_output: Mapped[str] = mapped_column(String(16))
    context_tokens: Mapped[int]
    max_output_tokens: Mapped[int]
    timeout_seconds: Mapped[int]
    # Privacy class of this model connection, confirmed by an admin (0.5.0, ADR-0014); NULL
    # (new and migrated models) means "not classified": no document data at all.
    privacy_class: Mapped[int | None] = mapped_column(SmallInteger)
    # What the model is used for (0.8.0, ADR-0023): metadata suggestions and chat (text) and/or
    # text recognition from page images (OCR, needs image input). Set by the admin.
    text_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    ocr_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class SystemSettings(Base):
    """Instance-wide switches set by admins; exactly one row (``id = 1``)."""

    __tablename__ = "system_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="single_row"),
        CheckConstraint("default_document_class BETWEEN 1 AND 3", name="default_class_valid"),
        CheckConstraint("task_preview IN ('thumbnail', 'link')", name="task_preview_valid"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, default=1)
    # Kill switch for external AI providers (FR-32): document text never leaves the house
    # while this is false, not even for suggestions that were already queued.
    external_ai_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Privacy class of new uploads (0.5.0, ADR-0014); class 1 unless an admin chose otherwise.
    default_document_class: Mapped[int] = mapped_column(
        SmallInteger, default=1, server_default=text("1")
    )
    # Task detail view (0.6.5, ADR-0017): show the Paperless-ngx thumbnail through DIGARTA
    # ("thumbnail") or only a link to the document in Paperless-ngx ("link").
    task_preview: Mapped[str] = mapped_column(
        String(16), default="thumbnail", server_default=text("'thumbnail'")
    )
    updated_at: Mapped[datetime | None]
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
