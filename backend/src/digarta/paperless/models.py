"""Paperless-ngx instances (admin-managed) and per-user connections (ADR-0011)."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    LargeBinary,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, Timestamps, UUIDPrimaryKey, Versioned
from digarta.core.throttle import ThrottleRow


class PaperlessInstance(UUIDPrimaryKey, Timestamps, Versioned, Base):
    """A Paperless-ngx server. Only admins create, change and remove instances."""

    __tablename__ = "paperless_instances"
    __table_args__ = (
        CheckConstraint("char_length(name) BETWEEN 1 AND 64", name="name_length"),
        CheckConstraint("base_url ~ '^https?://'", name="base_url_scheme"),
    )

    name: Mapped[str] = mapped_column(String(64), unique=True)
    base_url: Mapped[str] = mapped_column(String(512))
    # 0.7.0 (ADR-0020): a tag every export to this instance gets, found or created by name.
    default_tag_enabled: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    default_tag_name: Mapped[str | None] = mapped_column(String(128))


class PaperlessConnection(UUIDPrimaryKey, Timestamps, Base):
    """A user's API token for one instance, encrypted with the master key (ADR-0005).

    The ciphertext is bound to user and instance (associated data), so it cannot be copied
    to another row. The fields of the last check are shown to the user.
    """

    __tablename__ = "paperless_connections"
    __table_args__ = (UniqueConstraint("user_id", "instance_id"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    instance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_instances.id", ondelete="CASCADE"), index=True
    )
    token_ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    key_id: Mapped[str] = mapped_column(String(16))
    paperless_username: Mapped[str | None] = mapped_column(String(150))
    paperless_version: Mapped[str | None] = mapped_column(String(32))
    checked_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(String(32))
    # Metadata cache (#27): requested, last attempt finished, last success, error of the last
    # attempt. A refresh is pending while requested_at is later than attempted_at.
    metadata_requested_at: Mapped[datetime | None]
    metadata_attempted_at: Mapped[datetime | None]
    metadata_refreshed_at: Mapped[datetime | None]
    metadata_error: Mapped[str | None] = mapped_column(String(32))


class PaperlessCheckThrottle(ThrottleRow, Base):
    """Token checks per user in a fixed window, so tokens cannot be guessed through DIGARTA."""

    __tablename__ = "paperless_check_throttle"


class PaperlessMetadata(Base):
    """One correspondent, document type, tag or custom field as seen by one connection (#27).

    ``details`` holds only validated fields: color, inbox flag and parent for tags; data type
    and select options for custom fields.
    """

    __tablename__ = "paperless_metadata"
    __table_args__ = (
        UniqueConstraint("connection_id", "kind", "paperless_id"),
        CheckConstraint(
            "kind IN ('correspondent', 'document_type', 'tag', 'custom_field')",
            name="kind_valid",
        ),
        CheckConstraint("paperless_id > 0", name="paperless_id_positive"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("paperless_connections.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(16))
    paperless_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(128))
    details: Mapped[dict[str, object]] = mapped_column(JSONB, default=dict)
