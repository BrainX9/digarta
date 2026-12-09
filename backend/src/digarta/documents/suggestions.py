"""AI metadata suggestions for a document (FR-33, FR-34, ADR-0008, #32).

The user starts a suggestion (READY_FOR_ANALYSIS or REVIEW_REQUIRED -> AI_PROCESSING); the
job asks the chosen model and stores the valid parts as a new revision with source ``ai``
(-> REVIEW_REQUIRED). A suggestion never approves or exports anything.
"""

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import structlog
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from digarta.ai import admin, privacy
from digarta.ai.models import AIModel, AIProviderRecord
from digarta.ai.provider import (
    CHARS_PER_TOKEN,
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
from digarta.documents import titles
from digarta.documents.metadata import KnownMetadata, RevisionContent
from digarta.documents.models import DocumentRevision, RevisionSource
from digarta.documents.revisions import known_metadata
from digarta.documents.service import DOCUMENT_LOCK, change_state
from digarta.documents.state import ErrorCode
from digarta.ingestion.models import Document, DocumentState
from digarta.ingestion.throttle import register_attempt
from digarta.invoices import tasklist
from digarta.jobs.enqueue import defer_in_transaction
from digarta.outbound.client import OutboundClient
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.rules import learned
from digarta.rules import runner as automation_runner
from digarta.rules.evaluate import resolve
from digarta.rules.examples import ExampleQuery, collect, render
from digarta.rules.examples import budget as example_budget
from digarta.rules.learned import (
    RuleExamples,
    apply_resolution,
    as_rules,
    facts_for,
    provenance_after,
)
from digarta.rules.provenance import Origin

log = structlog.get_logger(__name__)

S = DocumentState
SUGGEST_QUEUEING_LOCK: Final = "suggest:{id}"
STARTABLE: Final = frozenset({S.READY_FOR_ANALYSIS, S.REVIEW_REQUIRED})
AI_ERRORS: Final = {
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
    AIErrorCode.OUTPUT_TRUNCATED: ErrorCode.AI_OUTPUT_TRUNCATED,
}

Factory = async_sessionmaker[AsyncSession]


class SuggestionError(Exception):
    """``reason``: wrong_state, model_unavailable, external_disabled, instance_required,
    not_connected, metadata_unavailable or conflict."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def model_row(
    db: AsyncSession, model_id: uuid.UUID
) -> tuple[AIModel, AIProviderRecord] | None:
    """The model and its provider, read fresh from the database."""
    row = (
        await db.execute(
            select(AIModel, AIProviderRecord)
            .join(AIProviderRecord)
            .where(AIModel.id == model_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        return None
    model, provider = row
    return model, provider


async def ai_denial(
    db: AsyncSession, model_id: uuid.UUID, document_id: uuid.UUID, *, purpose: str = "text"
) -> str | None:
    """The central check right before document data goes to a model (FR-32, 0.5.0 ADR-0014).

    ``purpose``: ``text`` (suggestions, chat) or ``ocr`` (page images, 0.8.0); a model the
    admin has not enabled for that purpose counts as unavailable.

    ``None`` if allowed; otherwise model_unavailable, external_disabled, model_unclassified or
    privacy_class. Model, provider, kill switch and the document's privacy class are read fresh,
    so a change made a moment ago counts; nothing is cached between checks.
    """
    row = await model_row(db, model_id)
    if row is None or not admin.usable(*row, True):
        return "model_unavailable"
    model, provider = row
    if not (model.ocr_enabled if purpose == "ocr" else model.text_enabled):
        return "model_unavailable"
    if not admin.usable(model, provider, await admin.external_enabled(db)):
        return "external_disabled"
    document_class = await db.scalar(
        select(Document.privacy_class)
        .where(Document.id == document_id)
        .execution_options(populate_existing=True)
    )
    denial = privacy.decide(model.privacy_class, document_class)
    return denial.value if denial is not None else None


async def connected_instance(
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


async def load_entries(
    db: AsyncSession, user_id: uuid.UUID, instance_id: uuid.UUID
) -> list[MetadataEntry]:
    """The cached Paperless-ngx metadata of the user's connection, for the prompt."""
    connection = await db.scalar(
        select(PaperlessConnection.id).where(
            PaperlessConnection.user_id == user_id,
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
    return [
        MetadataEntry(MetadataKind(kind), pid, name, details)
        for kind, pid, name, details in rows.all()
    ]


async def load_pages(db: AsyncSession, document_id: uuid.UUID) -> list[str]:
    """The text per page; an OCR model's text replaces the page's own (0.8.0, ADR-0023)."""
    from digarta.documents.ocr import page_texts  # ocr imports this module

    return await page_texts(db, document_id)


def limits(model: AIModel) -> ModelLimits:
    return ModelLimits(
        context_tokens=model.context_tokens,
        max_output_tokens=model.max_output_tokens,
        timeout_seconds=model.timeout_seconds,
        structured_output=StructuredOutput(model.structured_output),
    )


PRIVACY_DENIALS: Final = frozenset(d.value for d in privacy.Denial)


class PrivacyBlockedError(Exception):
    """The privacy policy refused the transfer right before sending (ADR-0014)."""


async def audit_denial(
    db: AsyncSession,
    owner_id: uuid.UUID,
    document_id: uuid.UUID,
    model_id: uuid.UUID,
    reason: str,
) -> None:
    """Record a refused transfer for privacy reasons (no content) and commit it."""
    if reason not in PRIVACY_DENIALS:
        return
    model = await db.get(AIModel, model_id)
    await record_event(
        db,
        action="ai.blocked",
        outcome=Outcome.DENIED,
        actor_user_id=owner_id,
        object_type="document",
        object_id=str(document_id),
        details={"reason": reason, "model": model.name[:200] if model else None},
    )
    await db.commit()


async def audit_call(
    factory: Factory,
    owner_id: uuid.UUID,
    document_id: uuid.UUID,
    model: AIModel,
    provider_record: AIProviderRecord,
    *,
    error: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> None:
    """One audit entry per call (ADR-0008, #33), in its own transaction; never content."""
    details: dict[str, object] = {
        "provider": provider_record.name,
        "model": model.name[:200],
        "external": provider_record.external,
    }
    if error is not None:
        details["error_code"] = error
    if input_tokens is not None:
        details["input_tokens"] = input_tokens
    if output_tokens is not None:
        details["output_tokens"] = output_tokens
    async with factory() as audit_db:
        await record_event(
            audit_db,
            action="ai.call",
            outcome=Outcome.SUCCESS if error is None else Outcome.FAILURE,
            actor_user_id=owner_id,
            object_type="document",
            object_id=str(document_id),
            details=details,
        )
        await audit_db.commit()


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
    from digarta.documents.ocr import active_run

    if await active_run(db, document.id) is not None:
        raise SuggestionError("ocr_running")  # the text is still being recognised (0.8.0)
    denial = await ai_denial(db, model_id, document.id)
    if denial is not None:
        await audit_denial(db, principal.user_id, document.id, model_id, denial)
        raise SuggestionError(denial)
    instance = await connected_instance(db, principal.user_id, instance_id)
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


def filename_title(document: Document) -> str:
    return Path(document.original_filename or "").stem.strip()[:128] or "Document"


def keep_meaningful_title(
    merged: dict[str, object],
    base_title: str,
    previous: DocumentRevision | None,
    document: Document,
    start_title: str,
) -> list[dict[str, object]]:
    """0.8.0: the AI title replaces the current title only if that one says nothing (a generic
    file name, or a title from the AI or rules). Otherwise the current title stays in
    ``merged`` and the AI title is reported as an alternative the user can take over."""
    proposed = merged.get("title")
    if not isinstance(proposed, str) or proposed == base_title:
        return []
    source = (previous.provenance or {}).get("title", {}).get("source") if previous else None
    if previous is not None and not previous.provenance:
        source = "manual"  # revisions from before 0.7.0: the title was the user's
    if not titles.keep_title(
        base_title,
        source if isinstance(source, str) else None,
        document.original_filename,
        start_title,
    ):
        return []
    merged["title"] = base_title
    return [{"field": "title", "code": "alternative", "name": proposed}]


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
                await self._fail(db, document_id, AI_ERRORS[exc.code])
            except admin.AdminError:
                await self._fail(db, document_id, ErrorCode.AI_UNAVAILABLE)
            except SuggestionError:
                await self._fail(db, document_id, ErrorCode.NOT_CONNECTED)
            except PrivacyBlockedError:
                await self._fail(db, document_id, ErrorCode.AI_PRIVACY_BLOCKED)

    async def _fail(self, db: AsyncSession, document_id: uuid.UUID, code: ErrorCode) -> None:
        await db.rollback()
        document = await db.get_one(Document, document_id)
        if document.state == S.AI_PROCESSING:
            change_state(document, S.FAILED, now=self.now(), error_code=code)
            await db.commit()
            await automation_runner.after_suggestion_failed(
                self.factory, document_id, code.value, self.now()
            )

    async def _suggest(
        self,
        db: AsyncSession,
        document: Document,
        model_id: uuid.UUID,
        instance_id: uuid.UUID,
    ) -> None:
        row = await model_row(db, model_id)
        if row is None:
            raise AIError(AIErrorCode.UNREACHABLE)  # removed meanwhile
        model, provider_record = row
        await connected_instance(db, document.owner_id, instance_id)
        entries = await load_entries(db, document.owner_id, instance_id)
        pages = await load_pages(db, document.id)
        task_field = await tasklist.task_field(db, instance_id)
        known = await known_metadata(db, document.owner_id, instance_id)
        # 0.7.0 (ADR-0018): confirmed rules as examples, only those the model may see.
        found = await collect(
            db,
            [RuleExamples(known)],
            ExampleQuery(
                owner_id=document.owner_id,
                instance_id=instance_id,
                document_id=document.id,
                document_class=document.privacy_class,
                model_class=model.privacy_class,
                budget_chars=example_budget(model.context_tokens, CHARS_PER_TOKEN),
                facts=await facts_for(db, document, {"title": ""}, pages),
                names={(e.kind, e.paperless_id): e.name for e in entries},
                task_field=task_field,
            ),
        )
        prompt = build_prompt(
            pages,
            entries,
            context_tokens=model.context_tokens,
            max_output_tokens=model.max_output_tokens,
            task_field=task_field,
            examples=render(found),
        )
        # Checked again right before sending: a kill switch, a disabled provider/model or a
        # stricter privacy class takes effect even for suggestions already waiting (FR-32,
        # ADR-0014).
        denial = await ai_denial(db, model.id, document.id)
        if denial in PRIVACY_DENIALS:
            await audit_denial(db, document.owner_id, document.id, model.id, denial)
            raise PrivacyBlockedError
        if denial is not None:
            raise AIError(AIErrorCode.UNREACHABLE)
        provider = admin.provider_for(provider_record, self.box, self.client)
        try:
            result = await provider.complete_structured(
                StructuredRequest(
                    model=model.name,
                    system=prompt.system,
                    user=prompt.user,
                    schema=prompt.schema,
                    limits=limits(model),
                )
            )
        except AIError as exc:
            await audit_call(
                self.factory,
                document.owner_id,
                document.id,
                model,
                provider_record,
                error=exc.code.value,
            )
            raise
        await audit_call(
            self.factory,
            document.owner_id,
            document.id,
            model,
            provider_record,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        )
        await self._store(
            db,
            document,
            model,
            provider_record,
            instance_id,
            result.data,
            known,
            prompt.truncated,
            task_field,
            [(e.paperless_id, e.name) for e in entries if e.kind is MetadataKind.CORRESPONDENT],
            pages,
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
        task_field: int | None = None,
        correspondents: Sequence[tuple[int, str]] = (),
        pages: Sequence[str] = (),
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
            else RevisionContent(instance_id=instance_id, title=filename_title(locked))
        )
        suggestion = merge(answer, base, known, task_field, correspondents)
        now = self.now()
        # 0.7.0 (ADR-0018): the user's confirmed rules, applied by DIGARTA itself after the AI
        # answered; a rule value replaces the AI value, a tie between rules is reported.
        merged = suggestion.content.canonical()
        same = previous if previous is not None and previous.instance_id == instance_id else None
        title_report = keep_meaningful_title(
            merged, base.title, previous, locked, filename_title(locked)
        )
        start = provenance_after(same, merged, Origin.AI, filename_title(locked))
        checked = await learned.usable(db, locked.owner_id, instance_id, known, task_field)
        resolution = resolve(as_rules(checked), await facts_for(db, locked, merged, pages))
        ruled = apply_resolution(merged, start, resolution, task_field)
        # 0.7.0 (ADR-0019): if an automation started this suggestion, its metadata comes on top.
        overlaid = await automation_runner.overlay_for(
            db, locked.id, ruled.content, ruled.provenance, known, task_field
        )
        if overlaid is not None:
            ruled.content, ruled.provenance = overlaid
        content = RevisionContent.model_validate(ruled.content)
        report = (
            suggestion.report
            + title_report
            + ruled.report
            + ([{"field": "text", "code": "truncated"}] if truncated else [])
        )
        await learned.count_applied(db, ruled.applied, now)
        revision = DocumentRevision(
            id=uuid.uuid7(),
            document_id=locked.id,
            number=locked.revision_count + 1,
            instance_id=instance_id,
            content=content.canonical(),
            provenance=ruled.provenance,
            source=RevisionSource.AI.value,
            author_id=locked.owner_id,
            created_at=now,
            model_id=model.id,
            report=report,
            ai_external=provider_record.external,
        )
        db.add(revision)
        locked.revision_count = revision.number
        change_state(locked, S.REVIEW_REQUIRED, now=now)
        await automation_runner.after_suggestion(db, locked.id, now)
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
