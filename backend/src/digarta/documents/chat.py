"""The metadata chat of a document (FR-35, ADR-0008, #35).

The owner writes a message; the model answers with a short reply, streamed while it arrives,
and the complete metadata it suggests. The valid changes are kept as a *proposal* on the
answer. Only "apply" turns a proposal into a revision (source ``chat``), through the same
checks as a manual save. The chat never changes the document's state, never approves and
never exports.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.provider import AIError, AIErrorCode, ChatMessage, StructuredRequest
from digarta.ai.stream import ReplyExtractor
from digarta.ai.suggest import MAX_REPLY_LENGTH, build_chat_prompt, merge, proposal
from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.core.crypto import SecretBox
from digarta.documents.metadata import RevisionContent, clean
from digarta.documents.models import (
    ChatRole,
    DocumentChatLock,
    DocumentChatMessage,
    DocumentRevision,
    RevisionSource,
)
from digarta.documents.revisions import SavedRevision, known_metadata, save_revision
from digarta.documents.state import ErrorCode
from digarta.documents.suggestions import (
    AI_ERRORS,
    PRIVACY_DENIALS,
    SuggestionError,
    ai_denial,
    audit_call,
    audit_denial,
    connected_instance,
    filename_title,
    limits,
    load_entries,
    load_pages,
    model_row,
)
from digarta.ingestion.models import Document, DocumentState
from digarta.ingestion.throttle import register_attempt
from digarta.invoices import tasklist
from digarta.outbound.client import OutboundClient
from digarta.paperless.metadata import MetadataKind

log = structlog.get_logger(__name__)

S = DocumentState
MAX_MESSAGE_LENGTH: Final = 2000
MAX_MESSAGES: Final = 200
CHATTABLE: Final = frozenset({S.READY_FOR_ANALYSIS, S.REVIEW_REQUIRED})
# A lock outlives the model's timeout by this much before another turn may take it over.
LOCK_GRACE: Final = timedelta(seconds=60)

Factory = async_sessionmaker[AsyncSession]


class ChatError(Exception):
    """``reason``: wrong_state, model_unavailable, external_disabled, instance_required,
    not_connected, metadata_unavailable, chat_busy, too_many_messages, no_proposal,
    already_applied or outdated."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ChatTurn:
    """A started turn: the user's message is stored, the lock is held."""

    document_id: uuid.UUID
    owner_id: uuid.UUID
    model_id: uuid.UUID
    instance_id: uuid.UUID
    message: DocumentChatMessage


@dataclass(frozen=True)
class ChatEvent:
    """``delta`` (a piece of the reply), ``done`` (the stored answer) or ``error`` (a code)."""

    kind: str
    text: str = ""
    message: DocumentChatMessage | None = None


async def _owned(db: AsyncSession, principal: Principal, document_id: uuid.UUID) -> Document:
    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == principal.user_id)
    )
    if document is None:
        raise ObjectNotFoundError
    return document


async def _current(db: AsyncSession, document: Document) -> DocumentRevision | None:
    if not document.revision_count:
        return None
    return await db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.number == document.revision_count,
        )
    )


def _base(
    document: Document, current: DocumentRevision | None, instance_id: uuid.UUID
) -> RevisionContent:
    if current is not None:
        return RevisionContent.model_validate(current.content)
    return RevisionContent(instance_id=instance_id, title=filename_title(document))


async def list_messages(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID
) -> list[DocumentChatMessage]:
    await _owned(db, principal, document_id)
    return list(
        await db.scalars(
            select(DocumentChatMessage)
            .where(DocumentChatMessage.document_id == document_id)
            .order_by(DocumentChatMessage.created_at, DocumentChatMessage.id)
        )
    )


async def start_chat(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    *,
    model_id: uuid.UUID,
    instance_id: uuid.UUID | None,
    message: str,
    now: datetime,
    settings: Settings,
) -> ChatTurn:
    """Check everything, take the lock and store the user's message (counts as an upload)."""
    await register_attempt(db, principal.user_id, now=now, settings=settings)
    document = await _owned(db, principal, document_id)
    if DocumentState(document.state) not in CHATTABLE:
        raise ChatError("wrong_state")
    denial = await ai_denial(db, model_id, document.id)
    if denial is not None:
        await audit_denial(db, principal.user_id, document.id, model_id, denial)
        raise ChatError(denial)
    available = await model_row(db, model_id)
    if available is None:  # pragma: no cover - ai_denial found it a moment ago
        raise ChatError("model_unavailable")
    model, _ = available
    current = await _current(db, document)
    try:
        # The chat works on the instance of the current revision, if there is one.
        instance = await connected_instance(
            db, principal.user_id, current.instance_id if current is not None else instance_id
        )
    except SuggestionError as exc:
        raise ChatError(exc.reason) from None
    count = await db.scalar(
        select(func.count())
        .select_from(DocumentChatMessage)
        .where(DocumentChatMessage.document_id == document.id)
    )
    if (count or 0) + 2 > MAX_MESSAGES:
        raise ChatError("too_many_messages")
    stale = now - timedelta(seconds=model.timeout_seconds) - LOCK_GRACE
    statement = insert(DocumentChatLock).values(document_id=document.id, started_at=now)
    taken = await db.scalar(
        statement.on_conflict_do_update(
            index_elements=[DocumentChatLock.document_id],
            set_={"started_at": now},
            where=DocumentChatLock.started_at < stale,
        ).returning(DocumentChatLock.document_id)
    )
    if taken is None:
        await db.rollback()
        raise ChatError("chat_busy")
    entry = DocumentChatMessage(
        id=uuid.uuid7(),
        document_id=document.id,
        role=ChatRole.USER.value,
        content=message,
        created_at=now,
    )
    db.add(entry)
    await db.commit()
    return ChatTurn(document.id, principal.user_id, model_id, instance, entry)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ChatRunner:
    """Runs one chat turn and yields its events; always releases the lock."""

    factory: Factory
    box: SecretBox | None
    client: OutboundClient
    now: Callable[[], datetime] = _now

    async def run(self, turn: ChatTurn) -> AsyncIterator[ChatEvent]:
        try:
            async for event in self._run(turn):
                yield event
        finally:
            # Also when the browser goes away (cancellation): the lock must not stay.
            await asyncio.shield(self._release(turn.document_id))

    async def _release(self, document_id: uuid.UUID) -> None:
        async with self.factory() as db:
            await db.execute(
                delete(DocumentChatLock).where(DocumentChatLock.document_id == document_id)
            )
            await db.commit()

    async def _run(self, turn: ChatTurn) -> AsyncIterator[ChatEvent]:
        async with self.factory() as db:
            document = await db.get(Document, turn.document_id)
            if document is None:  # deleted after the message was stored
                return
            row = await model_row(db, turn.model_id)
            # Checked again right before sending: kill switch (FR-32) and privacy class
            # (ADR-0014). The whole chat (history included) follows the document's class.
            denial = await ai_denial(db, turn.model_id, document.id)
            if row is None or denial is not None:
                await audit_denial(db, turn.owner_id, document.id, turn.model_id, denial or "")
                code = (
                    ErrorCode.AI_PRIVACY_BLOCKED
                    if denial in PRIVACY_DENIALS
                    else ErrorCode.AI_UNAVAILABLE
                )
                yield await self._failed(db, turn, code)
                return
            model, provider_record = row
            current = await _current(db, document)
            base = _base(document, current, turn.instance_id)
            history = [
                ChatMessage(m.role, m.content)
                for m in await db.scalars(
                    select(DocumentChatMessage)
                    .where(
                        DocumentChatMessage.document_id == document.id,
                        DocumentChatMessage.id != turn.message.id,
                        DocumentChatMessage.error_code.is_(None),
                    )
                    .order_by(DocumentChatMessage.created_at, DocumentChatMessage.id)
                )
            ]
            task_field = await tasklist.task_field(db, turn.instance_id)
            entries = await load_entries(db, turn.owner_id, turn.instance_id)
            prompt = build_chat_prompt(
                await load_pages(db, document.id),
                entries,
                base,
                history,
                turn.message.content,
                context_tokens=model.context_tokens,
                max_output_tokens=model.max_output_tokens,
                task_field=task_field,
            )
            request = StructuredRequest(
                model=model.name,
                system=prompt.system,
                user=prompt.user,
                schema=prompt.schema,
                limits=limits(model),
                schema_name="chat",
                history=[ChatMessage("user", prompt.context), *prompt.history],
            )
            extractor = ReplyExtractor()
            streamed = False
            try:
                provider = admin.provider_for(provider_record, self.box, self.client)
                result = None
                async for item in provider.stream_structured(request):
                    if isinstance(item, str):
                        text = extractor.feed(item)
                        if text:
                            streamed = True
                            yield ChatEvent("delta", text=text)
                    else:
                        result = item
                if result is None:
                    raise AIError(AIErrorCode.INVALID_RESPONSE)
            except AIError as exc:
                await audit_call(
                    self.factory,
                    turn.owner_id,
                    document.id,
                    model,
                    provider_record,
                    error=exc.code.value,
                )
                await log.awarning(
                    "ai chat failed", document_id=str(document.id), error_code=exc.code.value
                )
                yield await self._failed(db, turn, AI_ERRORS[exc.code])
                return
            except admin.AdminError:
                yield await self._failed(db, turn, ErrorCode.AI_UNAVAILABLE)
                return
            await audit_call(
                self.factory,
                turn.owner_id,
                document.id,
                model,
                provider_record,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
            )
            reply_value = result.data.get("reply")
            reply = clean(reply_value, MAX_REPLY_LENGTH) if isinstance(reply_value, str) else ""
            if not streamed and reply:
                yield ChatEvent("delta", text=reply)
            metadata = result.data.get("metadata")
            known = await known_metadata(db, turn.owner_id, turn.instance_id)
            suggestion = merge(
                metadata if isinstance(metadata, dict) else {},
                base,
                known,
                task_field,
                [(e.paperless_id, e.name) for e in entries if e.kind is MetadataKind.CORRESPONDENT],
            )
            changes = proposal(base, suggestion.content)
            fields = changes.get("custom_fields")
            report = [  # the task reason only where the answer sets the task field
                r
                for r in suggestion.report
                if r["field"] != "task" or (isinstance(fields, dict) and str(task_field) in fields)
            ] + ([{"field": "text", "code": "truncated"}] if prompt.truncated else [])
            answer = DocumentChatMessage(
                id=uuid.uuid7(),
                document_id=document.id,
                role=ChatRole.ASSISTANT.value,
                content=reply,
                created_at=self.now(),
                model_id=model.id,
                ai_external=provider_record.external,
                instance_id=turn.instance_id,
                base_revision=document.revision_count,
                proposal=changes or None,
                report=report,
            )
            db.add(answer)
            await record_event(
                db,
                action="document.chat",
                outcome=Outcome.SUCCESS,
                actor_user_id=turn.owner_id,
                object_type="document",
                object_id=str(document.id),
                details={
                    "model": model.name[:200],
                    "provider": provider_record.name,
                    "count": len(changes),
                },
            )
            await db.commit()
            yield ChatEvent("done", message=answer)

    async def _failed(
        self,
        db: AsyncSession,
        turn: ChatTurn,
        code: ErrorCode,
    ) -> ChatEvent:
        answer = DocumentChatMessage(
            id=uuid.uuid7(),
            document_id=turn.document_id,
            role=ChatRole.ASSISTANT.value,
            content="",
            created_at=self.now(),
            model_id=turn.model_id,
            instance_id=turn.instance_id,
            error_code=code.value,
        )
        db.add(answer)
        await db.commit()
        return ChatEvent("error", text=code.value, message=answer)


async def apply_proposal(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    message_id: uuid.UUID,
    *,
    now: datetime,
) -> SavedRevision:
    """Turn an answer's proposal into a revision (source ``chat``), checked like a save."""
    document = await _owned(db, principal, document_id)
    message = await db.scalar(
        select(DocumentChatMessage).where(
            DocumentChatMessage.id == message_id,
            DocumentChatMessage.document_id == document.id,
        )
    )
    if message is None:
        raise ObjectNotFoundError
    if (
        message.role != ChatRole.ASSISTANT.value
        or not message.proposal
        or message.instance_id is None
    ):
        raise ChatError("no_proposal")
    if message.applied_revision is not None:
        raise ChatError("already_applied")
    if message.rejected_at is not None:
        raise ChatError("rejected")
    current = await _current(db, document)
    if current is not None and current.instance_id != message.instance_id:
        raise ChatError("outdated")
    base = _base(document, current, message.instance_id)
    known = await known_metadata(db, principal.user_id, message.instance_id)
    # Applied on top of the *current* revision and checked against fresh metadata.
    merged = merge(dict(message.proposal), base, known)
    saved = await save_revision(
        db,
        principal,
        document_id,
        merged.content,
        base_revision=document.revision_count,
        now=now,
        source=RevisionSource.CHAT,
    )
    message = await db.get_one(DocumentChatMessage, message_id)
    message.applied_revision = saved.revision.number
    await db.commit()
    return saved


async def reject_proposal(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    message_id: uuid.UUID,
    *,
    now: datetime,
) -> DocumentChatMessage:
    """Decline an answer's proposal (0.8.0): nothing changes in the metadata, and the
    proposal can no longer be applied. Repeating it is harmless."""
    document = await _owned(db, principal, document_id)
    message = await db.scalar(
        select(DocumentChatMessage)
        .where(
            DocumentChatMessage.id == message_id,
            DocumentChatMessage.document_id == document.id,
        )
        .with_for_update()
    )
    if message is None:
        raise ObjectNotFoundError
    if message.role != ChatRole.ASSISTANT.value or not message.proposal:
        raise ChatError("no_proposal")
    if message.applied_revision is not None:
        raise ChatError("already_applied")
    if message.rejected_at is None:
        message.rejected_at = now
        await db.commit()
    return message
