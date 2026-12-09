"""Metadata revisions and approval of a document (ADR-0003, FR-42, FR-43, #28).

Web session with CSRF only, owner only (foreign IDs answer 404). Field errors answer 422 with
``{"detail": "invalid_metadata", "errors": [{"field": ..., "code": ...}]}``.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StringConstraints

from digarta.api.v1.documents import DocumentInfo
from digarta.api.v1.paperless import get_outbound_client, get_secret_box
from digarta.auth.dependencies import AppSettings, CurrentPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.documents import correspondents, export, revisions, suggestions
from digarta.documents.metadata import FieldError, KnownMetadata, RevisionContent
from digarta.documents.models import DocumentRevision, RevisionSource
from digarta.ingestion.throttle import UploadThrottledError
from digarta.outbound.client import OutboundClient
from digarta.rules import learned
from digarta.rules.model import Condition, Consequence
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
    name: str | None = Field(
        default=None,
        description="Only for code 'new_correspondent': the name the AI proposes (ADR-0016); "
        "for code 'alternative' (field title, 0.8.0): the AI's title, the current one was kept",
        exclude_if=lambda value: value is None,
    )
    candidates: list[int] | None = Field(
        default=None,
        description="Only for code 'new_correspondent': similar existing correspondents",
        exclude_if=lambda value: value is None,
    )
    rules: list[str] | None = Field(
        default=None,
        description="Only for code 'rule_conflict': the learned rules that disagree (0.7.0)",
        exclude_if=lambda value: value is None,
    )


class MetadataProblem(BaseModel):
    detail: str
    errors: list[FieldErrorInfo] = []


class SaveRevisionRequest(BaseModel):
    base_revision: Annotated[int, Field(ge=0, description="The revision the user edited (0: none)")]
    content: RevisionContent


class ProvenanceInfo(BaseModel):
    source: str = Field(
        description="ai, rule, automation, manual, chat, paperless or filename (0.7.0)"
    )
    rules: list[str] = Field(default=[], description="Rule IDs behind a rule value")


def _provenance(value: dict[str, object]) -> ProvenanceInfo:
    rules = value.get("rules")
    return ProvenanceInfo(
        source=str(value.get("source", "manual")),
        rules=[str(r) for r in rules] if isinstance(rules, list) else [],
    )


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
    provenance: dict[str, ProvenanceInfo] = Field(
        default={},
        description="Origin per value: title, created, correspondent, document_type, "
        "archive_serial_number, tags.<id>, custom_fields.<id> (empty before 0.7.0)",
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
            provenance={
                key: _provenance(value)
                for key, value in (revision.provenance or {}).items()
                if isinstance(value, dict)
            },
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


class CreateCorrespondentRequest(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)] = (
        Field(description="The name to create; the user may have edited the AI's proposal")
    )
    base_revision: Annotated[int, Field(ge=1, description="The revision the user saw")]


class CreatedCorrespondentInfo(SavedRevisionInfo):
    correspondent: int = Field(description="Paperless-ngx ID of the correspondent")
    correspondent_name: str
    correspondent_created: bool = Field(
        description="False if Paperless-ngx already had a correspondent of this name"
    )


class CorrespondentProblem(BaseModel):
    detail: str
    correspondent: int | None = Field(
        default=None, description="created_not_applied: the correspondent that was created"
    )


@router.post(
    "/{document_id}/correspondents",
    response_model=CreatedCorrespondentInfo,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {"description": "session_required: only in a signed-in session"},
        404: _ERRORS[404],
        409: {
            "model": CorrespondentProblem,
            "description": "wrong_state, revision_outdated, no_revision, not_connected, a "
            "Paperless-ngx code (nothing created), or created_not_applied (created, but the "
            "revision was not saved)",
        },
    },
)
async def create_correspondent(
    document_id: uuid.UUID,
    body: CreateCorrespondentRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> CreatedCorrespondentInfo | JSONResponse:
    """Create the correspondent in Paperless-ngx with the user's own token (or use the one of
    that name) and set it in a new revision (0.6.0, ADR-0016). The export needs its own
    approval."""
    if principal.auth_method != "session":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "session_required")
    name = correspondents.clean_name(body.name)
    if not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_name")
    try:
        done = await correspondents.create_and_apply(
            db,
            principal,
            document_id,
            name,
            base_revision=body.base_revision,
            box=box,
            client=client,
            now=now,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except correspondents.CorrespondentError as exc:
        problem_body = CorrespondentProblem(detail=exc.reason, correspondent=exc.correspondent_id)
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content=problem_body.model_dump())
    return CreatedCorrespondentInfo(
        document=DocumentInfo.of(done.saved.document),
        revision=RevisionInfo.of(done.saved.revision),
        created=done.saved.created,
        correspondent=done.paperless_id,
        correspondent_name=done.name,
        correspondent_created=done.created,
    )


# --- Learned rules (0.7.0, ADR-0018) -----------------------------------------------------------


class RulesSuggestionRequest(BaseModel):
    instance_id: uuid.UUID | None = Field(
        default=None, description="Paperless-ngx instance; optional with a single connection"
    )


@router.post(
    "/{document_id}/suggestions/rules",
    response_model=SavedRevisionInfo,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_ERRORS,
        409: {
            "model": MetadataProblem,
            "description": "wrong_state, no_matching_rules, instance_required, not_connected, "
            "metadata_unavailable, revision_outdated",
        },
    },
)
async def suggest_from_rules(
    document_id: uuid.UUID,
    body: RulesSuggestionRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
) -> SavedRevisionInfo | JSONResponse:
    """A suggestion from the user's confirmed rules only: no AI, nothing leaves DIGARTA."""
    try:
        saved = await learned.suggest_from_rules(
            db, principal, document_id, instance_id=body.instance_id, now=now
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except (learned.RuleError, suggestions.SuggestionError) as exc:
        return problem(exc.reason, [], status.HTTP_409_CONFLICT)
    except revisions.RevisionError as exc:
        return conflict(exc)
    return SavedRevisionInfo(
        document=DocumentInfo.of(saved.document),
        revision=RevisionInfo.of(saved.revision),
        created=saved.created,
    )


class RuleCandidateInfo(BaseModel):
    """A proposal for "Remember as rule?"; nothing is stored until the user confirms it."""

    instance_id: uuid.UUID
    document_id: uuid.UUID
    conditions: list[Condition]
    consequences: list[Consequence]
    privacy_class: int


@router.get(
    "/{document_id}/rule-candidate",
    response_model=RuleCandidateInfo | None,
    responses={404: _ERRORS[404]},
)
async def rule_candidate(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> RuleCandidateInfo | None:
    """What the user's last correction could become as a rule (``null`` if nothing fits)."""

    async def known_for(instance_id: uuid.UUID) -> tuple[KnownMetadata, int | None]:
        known = await revisions.known_metadata(db, principal.user_id, instance_id)
        return known, await learned.task_field_of(db, instance_id)

    try:
        found = await learned.candidate(db, principal, document_id, known_for)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    if found is None:
        return None
    return RuleCandidateInfo(
        instance_id=found.instance_id,
        document_id=found.document_id,
        conditions=found.conditions,
        consequences=found.consequences,
        privacy_class=found.privacy_class,
    )
