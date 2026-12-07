"""User accounts (FR-01, FR-03)."""

from enum import StrEnum

from sqlalchemy import CheckConstraint, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from digarta.core.models import Base, Timestamps, UUIDPrimaryKey, Versioned


class Role(StrEnum):
    USER = "user"
    ADMIN = "admin"


class User(UUIDPrimaryKey, Timestamps, Versioned, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'admin')", name="role_valid"),
        Index("uq_users_username_lower", text("lower(username)"), unique=True),
    )

    username: Mapped[str] = mapped_column(String(64))
    display_name: Mapped[str] = mapped_column(String(128), default="")
    email: Mapped[str | None] = mapped_column(String(254))
    # NULL for accounts that sign in only through an external identity provider (later OIDC).
    password_hash: Mapped[str | None] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default=Role.USER.value)
    is_active: Mapped[bool] = mapped_column(default=True)
    # 0.7.0 (ADR-0019): set by an admin; needed for sensitive automation actions (lowering a
    # privacy class, automatic AI, automatic approval, automatic export).
    automation_allowed: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    # Personal settings validated by their owners' modules, e.g. {"invoice_columns": [...]}.
    preferences: Mapped[dict[str, object]] = mapped_column(
        JSONB, default=dict, server_default=text("'{}'::jsonb")
    )
