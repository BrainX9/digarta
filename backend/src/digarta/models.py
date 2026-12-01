"""Imports every model module so ``Base.metadata`` is complete (Alembic, tests)."""

from digarta.audit.models import AuditEvent
from digarta.core.models import Base
from digarta.users.models import User

__all__ = ["AuditEvent", "Base", "User"]
