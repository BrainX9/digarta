"""AI metadata suggestions for a document (FR-33, FR-34, ADR-0008, #32).

The user starts a suggestion (READY_FOR_ANALYSIS or REVIEW_REQUIRED -> AI_PROCESSING); the
job asks the chosen model and stores the valid parts as a new revision with source ``ai``
(-> REVIEW_REQUIRED). A suggestion never approves or exports anything.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import structlog
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from digarta.ai import admin
from digarta.ai.models import AIModel, AIProviderRecord
from digarta.ai.provider import (
    AIError,
    AIErrorCode,
    ModelLimits,
    StructuredOutput,
    StructuredRequest,
)
from digarta.ai.suggest import MetadataEntry, build_prompt, merge
from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.core.crypto import SecretBox
from digarta.documents.metadata import KnownMetadata, RevisionContent
from digarta.documents.models import DocumentRevision, RevisionSource
from digarta.documents.revisions import known_metadata
from digarta.documents.service import DOCUMENT_LOCK, change_state
from digarta.documents.state import ErrorCode
from digarta.ingestion.models import Document, DocumentState
from digarta.ingestion.throttle import register_attempt
from digarta.jobs.enqueue import defer_in_transaction
from digarta.outbound.client import OutboundClient
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.processing.models import DocumentText

log = structlog.get_logger(__name__)

S = DocumentState
SUGGEST_QUEUEING_LOCK: Final = "suggest:{id}"
STARTABLE: Final = frozenset({S.READY_FOR_ANALYSIS, S.REVIEW_REQUIRED})
_ERRORS: Final = {
    AIErrorCode.UNREACHABLE: ErrorCode.AI_UNAVAILABLE,
    AIErrorCode.TARGET_BLOCKED: ErrorCode.AI_UNAVAILABLE,
    AIErrorCode.HTTPS_REQUIRED: ErrorCode.AI_UNAVAILABLE,
    AIErrorCode.TIMEOUT: ErrorCode.AI_TIMEOUT,
    AIErrorCode.KEY_REJECTED: ErrorCode.AI_REJECTED,
    AIErrorCode.MODEL_NOT_FOUND: ErrorCode.AI_REJECTED,
    AIErrorCode.REJECTED: ErrorCode.AI_REJECTED,
    AIErrorCode.RATE_LIMITED: ErrorCode.AI_REJECTED,
    AIErrorCode.CONTEXT_TOO_LONG: ErrorCode.AI_REJECTED,
    AIErrorCode.INVALID_RESPONSE: ErrorCode.AI_INVALID_OUTPUT,
    AIErrorCode.OUTPUT_TRUNCATED: ErrorCode.AI_INVALID_OUTPUT,
}

Factory = async_sessionmaker[AsyncSession]


class SuggestionError(Exception):
    """``reason``: wrong_state, model_unavailable, instance_required, not_connected,
    metadata_unavailable or conflict."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def _available_model(
    db: AsyncSession, model_id: uuid.UUID
) -> tuple[AIModel, AIProviderRecord] | None:
    row = (
        await db.execute(
            select(AIModel, AIProviderRecord)
            .join(AIProviderRecord)
            .where(
                AIModel.id == model_id,
                AIModel.enabled.is_(True),
                AIProviderRecord.enabled.is_(True),
            )
        )
    ).one_or_none()
    if row is None:
        return None
    model, provider = row
    return model, provider


async def _instance(
    db: AsyncSession, user_id: uuid.UUID, instance_id: uuid.UUID | None
) -> uuid.UUID:
    connections = list(
        await db.scalars(select(PaperlessConnection).where(PaperlessConnection.user_id == user_id))
    )
    if instance_id is None:
        if len(connections) != 1:
            raise SuggestionError("instance_required" if connections else "not_connected")
        connection = connections[0]
    else:
        match = [c for c in connections if c.instance_id == instance_id]
        if not match:
            raise SuggestionError("not_connected")
        connection = match[0]
    if connection.metadata_refreshed_at is None:
        raise SuggestionError("metadata_unavailable")
    return connection.instance_id


async def start_suggestion(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    model_id: uuid.UUID,
    instance_id: uuid.UUID | None,
    now: datetime,
    settings: Settings,
) -> Document:
    """Move to AI_PROCESSING and enqueue the job; counts against the upload rate limit."""
    from digarta.ai.tasks import suggest_metadata  # tasks import this module

    await register_attempt(db, principal.user_id, now=now, settings=settings)
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.owner_id == principal.user_id)
        .with_for_update(key_share=True)
    )
    if document is None:
        raise ObjectNotFoundError
    if DocumentState(document.state) not in STARTABLE:
        raise SuggestionError("wrong_state")
    if await _available_model(db, model_id) is None:
        raise SuggestionError("model_unavailable")
    instance = await _instance(db, principal.user_id, instance_id)
    try:
        change_state(document, S.AI_PROCESSING, now=now)
        await db.flush()
        await defer_in_transaction(
            db,
            suggest_metadata,
            queueing_lock=SUGGEST_QUEUEING_LOCK.format(id=document.id),
            lock=DOCUMENT_LOCK.format(id=document.id),
            document_id=str(document.id),
            model_id=str(model_id),
            instance_id=str(instance),
        )
        await db.commit()
    except StaleDataError, AlreadyEnqueued:
        await db.rollback()
        raise SuggestionError("conflict") from None
    await db.refresh(document)
    return document


def _now() -> datetime:
    return datetime.now(UTC)


def _filename_title(document: Document) -> str:
    return Path(document.original_filename or "").stem.strip()[:128] or "Document"


@dataclass
class SuggestionRunner:
    """Runs the suggestion job for one document."""

    factory: Factory
    box: SecretBox | None
    client: OutboundClient
    now: Callable[[], datetime] = _now

    async def run(
        self, document_id: uuid.UUID, model_id: uuid.UUID, instance_id: uuid.UUID
    ) -> None:
        async with self.factory() as db:
            document = await db.get(Document, document_id)
            if document is None or document.state != S.AI_PROCESSING:
                return  # done by an earlier delivery, or changed meanwhile
            try:
                await self._suggest(db, document, model_id, instance_id)
            except AIError as exc:
                await log.awarning(
                    "ai suggestion failed", document_id=str(document_id), error_code=exc.code.value
                )
                await self._fail(db, document_id, _ERRORS[exc.code])
            except admin.AdminError:
                await self._fail(db, document_id, ErrorCode.AI_UNAVAILABLE)
            except SuggestionError:
                await self._fail(db, document_id, ErrorCode.NOT_CONNECTED)

    async def _fail(self, db: AsyncSession, document_id: uuid.UUID, code: ErrorCode) -> None:
        await db.rollback()
        document = await db.get_one(Document, document_id)
        if document.state == S.AI_PROCESSING:
            change_state(document, S.FAILED, now=self.now(), error_code=code)
            await db.commit()

    async def _suggest(
        self,
        db: AsyncSession,
        document: Document,
        model_id: uuid.UUID,
        instance_id: uuid.UUID,
    ) -> None:
        available = await _available_model(db, model_id)
        if available is None:
            raise AIError(AIErrorCode.UNREACHABLE)  # disabled meanwhile
        model, provider_record = available
        await _instance(db, document.owner_id, instance_id)
        connection = await db.scalar(
            select(PaperlessConnection.id).where(
                PaperlessConnection.user_id == document.owner_id,
                PaperlessConnection.instance_id == instance_id,
            )
        )
        rows = await db.execute(
            select(
                PaperlessMetadata.kind,
                PaperlessMetadata.paperless_id,
                PaperlessMetadata.name,
                PaperlessMetadata.details,
            )
            .where(PaperlessMetadata.connection_id == connection)
            .order_by(PaperlessMetadata.kind, PaperlessMetadata.name)
        )
        entries = [
            MetadataEntry(MetadataKind(kind), pid, name, details)
            for kind, pid, name, details in rows.all()
        ]
        pages = list(
            await db.scalars(
                select(DocumentText.text)
                .where(DocumentText.document_id == document.id)
                .order_by(DocumentText.page)
            )
        )
        prompt = build_prompt(
            pages,
            entries,
            context_tokens=model.context_tokens,
            max_output_tokens=model.max_output_tokens,
        )
        provider = admin.provider_for(provider_record, self.box, self.client)
        result = await provider.complete_structured(
            StructuredRequest(
                model=model.name,
                system=prompt.system,
                user=prompt.user,
                schema=prompt.schema,
                limits=ModelLimits(
                    context_tokens=model.context_tokens,
                    max_output_tokens=model.max_output_tokens,
                    timeout_seconds=model.timeout_seconds,
                    structured_output=StructuredOutput(model.structured_output),
                ),
            )
        )
        known = await known_metadata(db, document.owner_id, instance_id)
        await self._store(
            db, document, model, provider_record, instance_id, result.data, known, prompt.truncated
        )

    async def _store(
        self,
        db: AsyncSession,
        document: Document,
        model: AIModel,
        provider_record: AIProviderRecord,
        instance_id: uuid.UUID,
        answer: dict[str, object],
        known: KnownMetadata,
        truncated: bool,
    ) -> None:
        locked = await db.scalar(
            select(Document)
            .where(Document.id == document.id)
            .with_for_update(key_share=True)
            # Re-read under the lock: the document may have changed while the model answered.
            .execution_options(populate_existing=True)
        )
        if locked is None or locked.state != S.AI_PROCESSING:
            return
        previous = None
        if locked.revision_count:
            previous = await db.scalar(
                select(DocumentRevision).where(
                    DocumentRevision.document_id == locked.id,
                    DocumentRevision.number == locked.revision_count,
                )
            )
        base = (
            RevisionContent.model_validate({**previous.content, "instance_id": str(instance_id)})
            if previous is not None
            else RevisionContent(instance_id=instance_id, title=_filename_title(locked))
        )
        suggestion = merge(answer, base, known)
        report = suggestion.report + ([{"field": "text", "code": "truncated"}] if truncated else [])
        now = self.now()
        revision = DocumentRevision(
            id=uuid.uuid7(),
            document_id=locked.id,
            number=locked.revision_count + 1,
            instance_id=instance_id,
            content=suggestion.content.canonical(),
            source=RevisionSource.AI.value,
            author_id=locked.owner_id,
            created_at=now,
            model_id=model.id,
            report=report,
        )
        db.add(revision)
        locked.revision_count = revision.number
        change_state(locked, S.REVIEW_REQUIRED, now=now)
        await record_event(
            db,
            action="document.suggest",
            outcome=Outcome.SUCCESS,
            actor_user_id=locked.owner_id,
            object_type="document",
            object_id=str(locked.id),
            details={
                "revision": revision.number,
                "model": model.name[:200],
                "provider": provider_record.name,
                "count": len(report),
            },
        )
        await db.commit()
        await log.ainfo(
            "ai suggestion stored",
            document_id=str(locked.id),
            revision=revision.number,
            dropped=len(suggestion.report),
            truncated=truncated,
        )
