"""Metadata revisions and approval of a document (ADR-0003, FR-42, FR-43, #28).

Web session with CSRF only, owner only (foreign IDs answer 404). Field errors answer 422 with
``{"detail": "invalid_metadata", "errors": [{"field": ..., "code": ...}]}``.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from digarta.api.v1.documents import DocumentInfo
from digarta.api.v1.paperless import get_secret_box
from digarta.auth.dependencies import AppSettings, CurrentPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.documents import export, revisions, suggestions
from digarta.documents.metadata import FieldError, RevisionContent
from digarta.documents.models import DocumentRevision, RevisionSource
from digarta.ingestion.throttle import UploadThrottledError
from digarta.storage.layout import StorageLayout

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


class FieldErrorInfo(BaseModel):
    field: str = Field(description="e.g. title, tags[2], custom_fields[0].value")
    code: str
    reason: str | None = Field(
        default=None,
        description="Only for field 'task': why the AI marked it as a task",
        exclude_if=lambda value: value is None,
    )


class MetadataProblem(BaseModel):
    detail: str
    errors: list[FieldErrorInfo] = []


class SaveRevisionRequest(BaseModel):
    base_revision: Annotated[int, Field(ge=0, description="The revision the user edited (0: none)")]
    content: RevisionContent


class RevisionInfo(BaseModel):
    number: int
    instance_id: uuid.UUID
    source: RevisionSource
    created_at: datetime
    content: RevisionContent
    model_id: uuid.UUID | None = Field(default=None, description="AI model of a suggestion")
    ai_external: bool | None = Field(
        default=None, description="The suggestion's provider was external (text left the house)"
    )
    report: list[FieldErrorInfo] = Field(
        default=[], description="Suggestion parts that were dropped, or the text was shortened"
    )

    @classmethod
    def of(cls, revision: DocumentRevision) -> RevisionInfo:
        return cls(
            number=revision.number,
            instance_id=revision.instance_id,
            source=RevisionSource(revision.source),
            created_at=revision.created_at,
            content=RevisionContent.model_validate(revision.content),
            model_id=revision.model_id,
            ai_external=revision.ai_external,
            report=[FieldErrorInfo(**item) for item in revision.report or []],
        )


class SavedRevisionInfo(BaseModel):
    document: DocumentInfo
    revision: RevisionInfo
    created: bool = Field(description="False if the content equals the current revision")


class ApproveRequest(BaseModel):
    revision: Annotated[int, Field(ge=1, description="The revision the user saw and approves")]


def problem(detail: str, errors: list[FieldError], code: int) -> JSONResponse:
    body = MetadataProblem(
        detail=detail, errors=[FieldErrorInfo(field=e.field, code=e.code) for e in errors]
    )
    return JSONResponse(status_code=code, content=body.model_dump())


def conflict(exc: revisions.RevisionError) -> JSONResponse:
    return problem(exc.reason, exc.errors, status.HTTP_409_CONFLICT)


_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown or foreign document"},
    409: {"model": MetadataProblem, "description": "State or revision conflict"},
}


@router.get(
    "/{document_id}/revisions",
    response_model=list[RevisionInfo],
    responses={404: _ERRORS[404]},
)
async def list_revisions(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> list[RevisionInfo]:
    """All metadata revisions, newest first."""
    try:
        return [
            RevisionInfo.of(r) for r in await revisions.list_revisions(db, principal, document_id)
        ]
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None


@router.post(
    "/{document_id}/revisions",
    response_model=SavedRevisionInfo,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_ERRORS,
        200: {"model": SavedRevisionInfo, "description": "Unchanged: the current revision"},
        422: {"model": MetadataProblem, "description": "invalid_metadata with field errors"},
    },
)
async def save_revision(
    document_id: uuid.UUID,
    body: SaveRevisionRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
) -> SavedRevisionInfo | JSONResponse:
    try:
        saved = await revisions.save_revision(
            db, principal, document_id, body.content, base_revision=body.base_revision, now=now
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except revisions.InvalidMetadataError as exc:
        return problem("invalid_metadata", exc.errors, status.HTTP_422_UNPROCESSABLE_CONTENT)
    except revisions.RevisionError as exc:
        return conflict(exc)
    info = SavedRevisionInfo(
        document=DocumentInfo.of(saved.document),
        revision=RevisionInfo.of(saved.revision),
        created=saved.created,
    )
    if not saved.created:
        return JSONResponse(status_code=status.HTTP_200_OK, content=info.model_dump(mode="json"))
    return info


@router.post(
    "/{document_id}/approval",
    response_model=DocumentInfo,
    responses=_ERRORS,
)
async def approve(
    document_id: uuid.UUID,
    body: ApproveRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
) -> DocumentInfo | JSONResponse:
    """Approve exactly this revision for the transfer; the file hash is checked and stored."""
    try:
        document = await revisions.approve(
            db,
            principal,
            document_id,
            body.revision,
            now=now,
            layout=StorageLayout(settings.data_dir),
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except revisions.RevisionError as exc:
        return conflict(exc)
    return DocumentInfo.of(document)


@router.delete(
    "/{document_id}/approval",
    response_model=DocumentInfo,
    responses=_ERRORS,
)
async def revoke(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession, now: Now
) -> DocumentInfo | JSONResponse:
    """Withdraw the approval; the document needs review again."""
    try:
        document = await revisions.revoke_approval(db, principal, document_id, now=now)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except revisions.RevisionError as exc:
        return conflict(exc)
    return DocumentInfo.of(document)


@router.post(
    "/{document_id}/export",
    response_model=DocumentInfo,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **_ERRORS,
        503: {"description": "encryption_unavailable: the server has no key file"},
    },
)
async def start_export(
    document_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
) -> DocumentInfo | JSONResponse:
    """Transfer the approved revision to Paperless-ngx; the state shows the progress."""
    if box is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "encryption_unavailable")
    try:
        document = await export.start_export(db, principal, document_id, now=now)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except export.ExportError as exc:
        return problem(exc.reason, [], status.HTTP_409_CONFLICT)
    return DocumentInfo.of(document)


class SuggestionRequest(BaseModel):
    model_id: uuid.UUID
    instance_id: uuid.UUID | None = Field(
        default=None, description="Paperless-ngx instance; optional with a single connection"
    )


@router.post(
    "/{document_id}/suggestions",
    response_model=DocumentInfo,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **_ERRORS,
        409: {
            "model": MetadataProblem,
            "description": "wrong_state, model_unavailable, external_disabled, "
            "instance_required, not_connected, metadata_unavailable or conflict",
        },
        429: {"description": "Upload rate limit reached (suggestions count against it)"},
    },
)
async def start_suggestion(
    document_id: uuid.UUID,
    body: SuggestionRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
) -> DocumentInfo | JSONResponse:
    """Ask an AI model for metadata; the result becomes a revision (never an approval)."""
    try:
        document = await suggestions.start_suggestion(
            db,
            principal,
            document_id,
            model_id=body.model_id,
            instance_id=body.instance_id,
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
    except suggestions.SuggestionError as exc:
        return problem(exc.reason, [], status.HTTP_409_CONFLICT)
    return DocumentInfo.of(document)
