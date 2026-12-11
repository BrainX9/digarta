"""The metadata chat of a document (FR-35, #35): history, a streamed turn, apply."""

import json
import uuid
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from digarta.api.v1.documents import DocumentInfo
from digarta.api.v1.paperless import get_outbound_client, get_secret_box
from digarta.api.v1.revisions import (
    FieldErrorInfo,
    MetadataProblem,
    RevisionInfo,
    SavedRevisionInfo,
    conflict,
    problem,
)
from digarta.auth.dependencies import AppSettings, CurrentPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.documents import chat, revisions
from digarta.documents.models import DocumentChatMessage
from digarta.ingestion.throttle import UploadThrottledError
from digarta.outbound.client import OutboundClient

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


class ChatMessageInfo(BaseModel):
    id: uuid.UUID
    role: str = Field(description="user or assistant")
    content: str
    created_at: datetime
    model_id: uuid.UUID | None = None
    ai_external: bool | None = None
    base_revision: int | None = Field(
        default=None, description="The revision the proposal was made against"
    )
    proposal: dict[str, Any] | None = Field(
        default=None,
        description="Validated changes (title, created, correspondent, document_type, tags, "
        "custom_fields by ID); becomes a revision only through apply",
    )
    report: list[FieldErrorInfo] = Field(default_factory=list)
    error_code: str | None = None
    applied_revision: int | None = None
    rejected_at: datetime | None = Field(
        default=None, description="The owner declined the proposal (0.8.0)"
    )
    instance_id: uuid.UUID | None = Field(
        default=None, description="The Paperless-ngx instance the answer refers to"
    )

    @classmethod
    def of(cls, message: DocumentChatMessage) -> ChatMessageInfo:
        return cls(
            id=message.id,
            role=message.role,
            content=message.content,
            created_at=message.created_at,
            model_id=message.model_id,
            ai_external=message.ai_external,
            base_revision=message.base_revision,
            proposal=message.proposal,
            report=[FieldErrorInfo(**r) for r in message.report or []],
            error_code=message.error_code,
            applied_revision=message.applied_revision,
            rejected_at=message.rejected_at,
            instance_id=message.instance_id,
        )


_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown or foreign document"},
}


@router.get("/{document_id}/chat", response_model=list[ChatMessageInfo], responses=_ERRORS)
async def list_chat(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> list[ChatMessageInfo]:
    """The chat history; only the document's owner sees it."""
    try:
        messages = await chat.list_messages(db, principal, document_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    return [ChatMessageInfo.of(m) for m in messages]


class ChatRequest(BaseModel):
    model_id: uuid.UUID
    instance_id: uuid.UUID | None = Field(
        default=None,
        description="Paperless-ngx instance without a revision yet; optional with one connection",
    )
    message: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=chat.MAX_MESSAGE_LENGTH),
    ]


def _sse(event: str, data: object) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


@router.post(
    "/{document_id}/chat",
    response_model=None,
    responses={
        **_ERRORS,
        200: {
            "content": {"text/event-stream": {}},
            "description": "Server-sent events: `delta` {text}, then `done` (the answer as "
            "ChatMessageInfo) or `error` {code, message}",
        },
        409: {
            "model": MetadataProblem,
            "description": "wrong_state, model_unavailable, external_disabled, "
            "instance_required, not_connected, metadata_unavailable, chat_busy or "
            "too_many_messages",
        },
        429: {"description": "Upload rate limit reached (chat messages count against it)"},
    },
)
async def send_chat_message(
    document_id: uuid.UUID,
    body: ChatRequest,
    request: Request,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> StreamingResponse | JSONResponse:
    """Send a message; the answer streams back. Changes come only as a proposal."""
    try:
        turn = await chat.start_chat(
            db,
            principal,
            document_id,
            model_id=body.model_id,
            instance_id=body.instance_id,
            message=body.message,
            now=now,
            settings=settings,
        )
    except UploadThrottledError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many requests",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except chat.ChatError as exc:
        return problem(exc.reason, [], status.HTTP_409_CONFLICT)
    runner = chat.ChatRunner(factory=request.app.state.session_factory, box=box, client=client)

    async def events() -> AsyncIterator[bytes]:
        yield _sse("message", ChatMessageInfo.of(turn.message).model_dump(mode="json"))
        async for event in runner.run(turn):
            info = (
                ChatMessageInfo.of(event.message).model_dump(mode="json")
                if event.message is not None
                else None
            )
            if event.kind == "delta":
                yield _sse("delta", {"text": event.text})
            elif event.kind == "done":
                yield _sse("done", info)
            else:
                yield _sse("error", {"code": event.text, "message": info})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        # No caching, and no buffering in reverse proxies, so the text arrives as it streams.
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post(
    "/{document_id}/chat/{message_id}/apply",
    response_model=SavedRevisionInfo,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_ERRORS,
        200: {"model": SavedRevisionInfo, "description": "Unchanged: the current revision"},
        409: {
            "model": MetadataProblem,
            "description": "no_proposal, already_applied, rejected, outdated, wrong_state, "
            "revision_outdated, too_many_revisions, or invalid_metadata with field errors "
            "(the current revision no longer matches the Paperless-ngx metadata)",
        },
    },
)
async def apply_chat_proposal(
    document_id: uuid.UUID,
    message_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
) -> SavedRevisionInfo | JSONResponse:
    """Turn the answer's proposal into a revision (source chat); never an approval."""
    try:
        saved = await chat.apply_proposal(db, principal, document_id, message_id, now=now)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    except chat.ChatError as exc:
        return problem(exc.reason, [], status.HTTP_409_CONFLICT)
    except revisions.RevisionError as exc:
        return conflict(exc)
    except revisions.InvalidMetadataError as exc:
        return problem("invalid_metadata", exc.errors, status.HTTP_409_CONFLICT)
    info = SavedRevisionInfo(
        document=DocumentInfo.of(saved.document),
        revision=RevisionInfo.of(saved.revision),
        created=saved.created,
    )
    if not saved.created:
        return JSONResponse(status_code=status.HTTP_200_OK, content=info.model_dump(mode="json"))
    return info


@router.post(
    "/{document_id}/chat/{message_id}/reject",
    response_model=ChatMessageInfo,
    responses={
        **_ERRORS,
        409: {"model": MetadataProblem, "description": "no_proposal or already_applied"},
    },
)
async def reject_chat_proposal(
    document_id: uuid.UUID,
    message_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
) -> ChatMessageInfo | JSONResponse:
    """Decline the answer's proposal (0.8.0); the metadata stay as they are."""
    try:
        message = await chat.reject_proposal(db, principal, document_id, message_id, now=now)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not found") from None
    except chat.ChatError as exc:
        return problem(exc.reason, [], status.HTTP_409_CONFLICT)
    return ChatMessageInfo.of(message)
