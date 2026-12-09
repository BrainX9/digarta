"""Imports every model module so ``Base.metadata`` is complete (Alembic, tests)."""

from digarta.ai.models import AIModel, AIProviderRecord, SystemSettings
from digarta.audit.models import AuditEvent
from digarta.auth.models import ApiKey, LoginThrottle, Session
from digarta.core.models import Base
from digarta.documents.models import (
    DocumentApproval,
    DocumentChatLock,
    DocumentChatMessage,
    DocumentExport,
    DocumentRevision,
)
from digarta.ingestion.models import Document, EmailAttachment, UploadThrottle
from digarta.invoices.models import (
    InvoiceBulkItem,
    InvoiceBulkOperation,
    InvoiceDocument,
    InvoiceSettings,
    InvoiceSync,
    TaskEvent,
    TaskRecord,
)
from digarta.paperless.models import (
    PaperlessCheckThrottle,
    PaperlessConnection,
    PaperlessInstance,
    PaperlessMetadata,
)
from digarta.processing.models import DocumentOcrPage, DocumentText, OcrRun
from digarta.rules.models import AutomationRule, AutomationRun, LearnedRule, RevisionCorrection
from digarta.users.models import User

__all__ = [
    "AIModel",
    "AIProviderRecord",
    "ApiKey",
    "AuditEvent",
    "AutomationRule",
    "AutomationRun",
    "Base",
    "Document",
    "DocumentApproval",
    "DocumentChatLock",
    "DocumentChatMessage",
    "DocumentExport",
    "DocumentOcrPage",
    "DocumentRevision",
    "DocumentText",
    "EmailAttachment",
    "InvoiceBulkItem",
    "InvoiceBulkOperation",
    "InvoiceDocument",
    "InvoiceSettings",
    "InvoiceSync",
    "LearnedRule",
    "LoginThrottle",
    "OcrRun",
    "PaperlessCheckThrottle",
    "PaperlessConnection",
    "PaperlessInstance",
    "PaperlessMetadata",
    "RevisionCorrection",
    "Session",
    "SystemSettings",
    "TaskEvent",
    "TaskRecord",
    "UploadThrottle",
    "User",
]
