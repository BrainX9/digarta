"""Paperless-ngx instances (admin-managed) and per-user connections (ADR-0011)."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, LargeBinary, String, UniqueConstraint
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


class PaperlessCheckThrottle(ThrottleRow, Base):
    """Token checks per user in a fixed window, so tokens cannot be guessed through DIGARTA."""

    __tablename__ = "paperless_check_throttle"
