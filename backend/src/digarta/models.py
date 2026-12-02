"""Imports every model module so ``Base.metadata`` is complete (Alembic, tests)."""

from digarta.audit.models import AuditEvent
from digarta.auth.models import ApiKey, LoginThrottle, Session
from digarta.core.models import Base
from digarta.ingestion.models import Document, UploadThrottle
from digarta.processing.models import DocumentText
from digarta.users.models import User

__all__ = [
    "ApiKey",
    "AuditEvent",
    "Base",
    "Document",
    "DocumentText",
    "LoginThrottle",
    "Session",
    "UploadThrottle",
    "User",
]
