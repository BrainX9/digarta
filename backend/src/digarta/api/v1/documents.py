"""Document endpoints. Upload accepts a Bearer API key (scope ``upload``) or a web session."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Final, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from digarta.ai import privacy
from digarta.ai.privacy import PrivacyClass
from digarta.auth.client_ip import public_base_url
from digarta.auth.dependencies import (
    AppSettings,
    CurrentPrincipal,
    DbSession,
    Now,
    require_scope,
)
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal, Scope
from digarta.documents import classification, deletion, ocr, retry
from digarta.documents.retry import is_retryable
from digarta.documents.state import ErrorCode, Stage
from digarta.ingestion import attachments
from digarta.ingestion.models import Document, DocumentState, UploadSource
from digarta.ingestion.preview import PREVIEW_HEADERS, preview_path
from digarta.ingestion.queries import MAX_PAGE_SIZE, get_document, list_documents
from digarta.ingestion.throttle import UploadThrottledError
from digarta.ingestion.upload import RejectReason, UploadRejectedError, receive_upload
from digarta.processing.models import OcrRun, TextSource
from digarta.storage.layout import FileKind, StorageLayout

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])
log = structlog.get_logger(__name__)

UploadPrincipal = Annotated[Principal, Depends(require_scope(Scope.UPLOAD))]
DeletePrincipal = Annotated[Principal, Depends(require_scope(Scope.DELETE))]

_STATUS: Final = {
    RejectReason.TOO_LARGE: (status.HTTP_413_CONTENT_TOO_LARGE, "file too large"),
    RejectReason.UNSUPPORTED_TYPE: (
        status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        "only PDF files and e-mail messages (EML) are accepted",
    ),
    RejectReason.MALFORMED: (
        status.HTTP_400_BAD_REQUEST,
        "expected multipart/form-data with exactly one file field named 'file'",
    ),
    RejectReason.STORAGE_FULL: (status.HTTP_507_INSUFFICIENT_STORAGE, "not enough storage space"),
    # Only if the existing document vanished meanwhile (deleted in the same instant).
    RejectReason.DUPLICATE: (status.HTTP_409_CONFLICT, "duplicate"),
}

# The body is parsed as a stream (no spooling), so FastAPI cannot infer the schema.
_UPLOAD_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


class UploadedDocument(BaseModel):
    """Answer of the upload (0.8.0, ADR-0022): 201 for a new document, 200 for a file the user
    already uploaded. Either way the file is stored durably in DIGARTA; text recognition, AI
    and the transfer to Paperless-ngx follow in the background (see ``state``)."""

    id: uuid.UUID
    duplicate: bool = Field(description="The same file was already uploaded; nothing new happened")
    state: DocumentState = Field(description="Processing state; not the delivery result")
    kind: FileKind
    filename: str | None
    size_bytes: int
    sha256: str
    privacy_class: int = Field(description="Privacy class of the document (1 to 3, ADR-0014)")
    created_at: datetime
    document_url: str | None = Field(
        description="Document page in the web UI; None if the address could not be determined"
    )

    @classmethod
    def of(cls, document: Document, *, duplicate: bool, base_url: str | None) -> UploadedDocument:
        return cls(
            id=document.id,
            duplicate=duplicate,
            state=DocumentState(document.state),
            kind=FileKind(document.kind),
            filename=document.original_filename,
            size_bytes=document.size_bytes,
            sha256=document.sha256,
            privacy_class=document.privacy_class,
            created_at=document.created_at,
            document_url=f"{base_url}/documents/{document.id}" if base_url else None,
        )


def _content_length(request: Request) -> int | None:
    value = request.headers.get("content-length")
    return int(value) if value and value.isdigit() else None


@router.post(
    "/upload",
    status_code=status.HTTP_201_CREATED,
    response_model=UploadedDocument,
    openapi_extra=_UPLOAD_BODY,
    responses={
        201: {"description": "Stored as a new document (Location: the document resource)"},
        200: {
            "model": UploadedDocument,
            "description": "The same file was already uploaded by this user (duplicate: true)",
        },
        400: {"description": "Malformed multipart body"},
        413: {"description": "File too large"},
        415: {"description": "Not a PDF or e-mail message"},
        429: {"description": "Too many uploads"},
        507: {"description": "Not enough storage space"},
    },
)
async def upload(
    request: Request,
    principal: UploadPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
    response: Response,
) -> UploadedDocument:
    base_url = public_base_url(request, settings.trusted_proxies)
    try:
        document = await receive_upload(
            db,
            principal,
            body=request.stream(),
            content_type=request.headers.get("content-type"),
            content_length=_content_length(request),
            layout=StorageLayout(settings.data_dir),
            settings=settings,
            now=now,
        )
    except UploadThrottledError as exc:
        await log.awarning("upload throttled", user_id=str(principal.user_id))
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many uploads",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    except UploadRejectedError as exc:
        if exc.reason is RejectReason.DUPLICATE and exc.document_id is not None:
            # 0.8.0: a repeated delivery is a success for the client (no new document, no new
            # job, no rules or automations run again). Only the user's own document is found.
            existing = await db.get(Document, exc.document_id)
            if existing is not None and existing.owner_id == principal.user_id:
                response.status_code = status.HTTP_200_OK
                response.headers["Location"] = f"/api/v1/documents/{existing.id}"
                return UploadedDocument.of(existing, duplicate=True, base_url=base_url)
        code, detail = _STATUS[exc.reason]
        raise HTTPException(code, detail) from None
    response.headers["Location"] = f"/api/v1/documents/{document.id}"
    return UploadedDocument.of(document, duplicate=False, base_url=base_url)


class DocumentInfo(BaseModel):
    id: uuid.UUID
    filename: str | None
    kind: FileKind
    state: DocumentState
    size_bytes: int
    sha256: str
    source: UploadSource
    created_at: datetime
    updated_at: datetime
    failed_stage: Stage | None = None
    error_code: ErrorCode | None = None
    parent_id: uuid.UUID | None = None
    attempt: int = Field(default=0, description="Number of failures so far")
    retryable: bool = Field(default=False, description="POST .../retry would be accepted")
    revision: int = Field(default=0, description="Number of the current metadata revision")
    approved_revision: int | None = Field(
        default=None, description="Revision with a valid approval (export uses exactly this one)"
    )
    approved_at: datetime | None = None
    paperless_document_id: int | None = Field(
        default=None, description="The document in Paperless-ngx after the transfer"
    )
    export_result: str | None = Field(
        default=None, description="created, already_present (duplicate) or found_by_checksum"
    )
    purged: bool = Field(
        default=False, description="Content deleted after the retention period (FR-54)"
    )
    privacy_class: PrivacyClass = Field(
        default=PrivacyClass.STRICT,
        description="1 green (strict) to 3 red; AI models need a class <= this (ADR-0014)",
    )

    @classmethod
    def of(cls, document: Document) -> DocumentInfo:
        return cls(
            id=document.id,
            filename=document.original_filename,
            kind=FileKind(document.kind),
            state=DocumentState(document.state),
            size_bytes=document.size_bytes,
            sha256=document.sha256,
            source=UploadSource(document.source),
            created_at=document.created_at,
            updated_at=document.updated_at,
            failed_stage=Stage(document.failed_stage) if document.failed_stage else None,
            error_code=ErrorCode(document.error_code) if document.error_code else None,
            parent_id=document.parent_id,
            attempt=document.attempt,
            retryable=is_retryable(document),
            revision=document.revision_count,
            approved_revision=document.approved_revision,
            approved_at=document.approved_at,
            paperless_document_id=document.paperless_document_id,
            export_result=document.export_result,
            purged=document.purged_at is not None,
            privacy_class=privacy.effective(document.privacy_class),
        )


class DocumentPage(BaseModel):
    items: list[DocumentInfo]
    next_before: uuid.UUID | None = None


@router.get("", response_model=DocumentPage)
async def list_own_documents(
    principal: CurrentPrincipal,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
    before: uuid.UUID | None = None,
) -> DocumentPage:
    """The signed-in user's documents, newest first. Admins see only their own as well."""
    documents, next_before = await list_documents(db, principal, limit=limit, before=before)
    return DocumentPage(items=[DocumentInfo.of(d) for d in documents], next_before=next_before)


@router.get("/{document_id}", response_model=DocumentInfo, responses={404: {}})
async def get_own_document(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> DocumentInfo:
    try:
        return DocumentInfo.of(await get_document(db, principal, document_id))
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None


class SetPrivacyClass(BaseModel):
    privacy_class: PrivacyClass
    confirm_downgrade: bool = Field(
        default=False, description="Required to lower the protection (towards class 3)"
    )


@router.put(
    "/{document_id}/privacy-class",
    response_model=DocumentInfo,
    responses={
        403: {"description": "session_required: lowering needs a signed-in session"},
        404: {"description": "Unknown or foreign document"},
        409: {"description": "confirmation_required: lowering needs confirm_downgrade"},
    },
)
async def set_document_privacy_class(
    document_id: uuid.UUID, body: SetPrivacyClass, principal: CurrentPrincipal, db: DbSession
) -> DocumentInfo:
    """Change the privacy class of an own document; it applies to the next AI transfer."""
    try:
        document = await classification.set_privacy_class(
            db,
            principal,
            document_id,
            body.privacy_class,
            confirm_downgrade=body.confirm_downgrade,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except classification.ClassificationError as exc:
        code = (
            status.HTTP_403_FORBIDDEN
            if exc.reason == "session_required"
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(code, exc.reason) from None
    return DocumentInfo.of(document)


@router.delete(
    "/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        403: {"description": "API key without the scope delete"},
        404: {"description": "Unknown or foreign document"},
        409: {"description": "export_running: a transfer to Paperless-ngx is in progress"},
    },
)
async def delete_own_document(
    document_id: uuid.UUID, principal: DeletePrincipal, db: DbSession, settings: AppSettings
) -> None:
    """Delete the document in DIGARTA only; Paperless-ngx is never changed."""
    try:
        await deletion.delete_document(db, principal, document_id, StorageLayout(settings.data_dir))
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except deletion.DeleteError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, exc.reason) from None


class AttachmentInfo(BaseModel):
    position: int
    filename: str | None
    content_type: str
    size_bytes: int
    supported: bool = Field(description="Only PDF attachments can become documents (ADR-0010)")
    child_document_id: uuid.UUID | None


class AttachmentConflict(BaseModel):
    detail: str
    document_id: uuid.UUID | None = None


@router.get(
    "/{document_id}/attachments",
    response_model=list[AttachmentInfo],
    responses={404: {"description": "Unknown document or not an e-mail"}},
)
async def list_email_attachments(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> list[AttachmentInfo]:
    try:
        rows = await attachments.list_attachments(db, principal, document_id)
    except ObjectNotFoundError, attachments.AttachmentError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    return [
        AttachmentInfo(
            position=row.position,
            filename=row.filename,
            content_type=row.content_type,
            size_bytes=row.size_bytes,
            supported=row.supported,
            child_document_id=row.child_document_id,
        )
        for row in rows
    ]


@router.post(
    "/{document_id}/attachments/{position}/import",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentInfo,
    responses={
        404: {"description": "Unknown document or attachment"},
        409: {
            "model": AttachmentConflict,
            "description": "not_ready, unsupported, unavailable, already_imported or duplicate",
        },
    },
)
async def import_email_attachment(
    document_id: uuid.UUID,
    position: Annotated[int, Path(ge=1, le=10_000)],
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
) -> DocumentInfo | JSONResponse:
    """Take a PDF attachment over as a separate document; its processing starts at once."""
    try:
        child = await attachments.import_attachment(
            db,
            principal,
            document_id,
            position,
            layout=StorageLayout(settings.data_dir),
            settings=settings,
            now=now,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except attachments.AttachmentError as exc:
        if exc.reason == "not_found":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "attachment not found") from None
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=AttachmentConflict(detail=exc.reason, document_id=exc.document_id).model_dump(
                mode="json"
            ),
        )
    return DocumentInfo.of(child)


@router.get(
    "/{document_id}/preview",
    response_class=FileResponse,
    responses={
        200: {"content": {"application/pdf": {}}, "description": "The PDF shown in the preview"},
        404: {"description": "Unknown document"},
        409: {"description": "No preview yet (still processing)"},
        410: {"description": "Content deleted after the retention period"},
    },
)
async def preview_document(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession, settings: AppSettings
) -> FileResponse:
    """PDF for the in-app preview (PDF.js); owner only. Never the raw e-mail."""
    try:
        document = await get_document(db, principal, document_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    if document.purged_at is not None:
        raise HTTPException(status.HTTP_410_GONE, "content deleted")
    path = preview_path(StorageLayout(settings.data_dir), document)
    if path is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no preview yet")
    return FileResponse(path, media_type="application/pdf", headers=PREVIEW_HEADERS)


class PageText(BaseModel):
    page: int
    source: TextSource | Literal["ocr_model"] = Field(
        description="native (text layer), ocr (Tesseract) or ocr_model (an OCR model, 0.8.0)"
    )
    text: str


@router.get(
    "/{document_id}/texts",
    response_model=list[PageText],
    responses={404: {"description": "Unknown document"}},
)
async def document_texts(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> list[PageText]:
    """Extracted text per page (empty until processing has finished); owner only."""
    try:
        await get_document(db, principal, document_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    return [
        PageText(
            page=page,
            source="ocr_model" if source == "ocr_model" else TextSource(source),
            text=text,
        )
        for page, source, text in await ocr.effective_pages(db, document_id)
    ]


class RetryConflict(BaseModel):
    detail: str


@router.post(
    "/{document_id}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=DocumentInfo,
    responses={
        404: {"description": "Unknown document"},
        409: {
            "model": RetryConflict,
            "description": "not_failed, not_retryable or conflict",
        },
        429: {"description": "Too many uploads and retries"},
    },
)
async def retry_failed_document(
    document_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
) -> DocumentInfo | JSONResponse:
    """Retry the failed stage: the document returns to its entry state (ADR-0003)."""
    try:
        document = await retry.retry_document(
            db, principal, document_id, now=now, settings=settings
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except UploadThrottledError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many uploads",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    except retry.RetryError as exc:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content=RetryConflict(detail=exc.reason).model_dump(),
        )
    return DocumentInfo.of(document)


# --- OCR models (0.8.0, ADR-0023) ------------------------------------------------------------


class OcrStartRequest(BaseModel):
    model_id: uuid.UUID
    scope: Literal["missing", "all"] = Field(
        default="missing", description="missing: pages without a text layer; all: every page"
    )


class OcrRunInfo(BaseModel):
    id: uuid.UUID
    model_id: uuid.UUID | None
    scope: str
    origin: str = Field(description="manual or automation")
    status: str = Field(description="queued, running, done, partial, failed or refused")
    error_code: str | None
    pages_total: int
    pages_done: int
    created_at: datetime
    finished_at: datetime | None

    @classmethod
    def of(cls, run: OcrRun) -> OcrRunInfo:
        return cls(
            id=run.id,
            model_id=run.model_id,
            scope=run.scope,
            origin=run.origin,
            status=run.status,
            error_code=run.error_code,
            pages_total=run.pages_total,
            pages_done=run.pages_done,
            created_at=run.created_at,
            finished_at=run.finished_at,
        )


class OcrConflict(BaseModel):
    detail: str


@router.post(
    "/{document_id}/ocr",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=OcrRunInfo,
    responses={
        404: {"description": "Unknown document"},
        409: {
            "model": OcrConflict,
            "description": "not_pdf, wrong_state, model_unavailable, external_disabled, "
            "model_unclassified, privacy_class, ocr_running or nothing_to_recognise",
        },
    },
)
async def start_ocr(
    document_id: uuid.UUID,
    body: OcrStartRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
) -> OcrRunInfo:
    """Recognise the text of the pages with an OCR model; the original stays unchanged."""
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.owner_id == principal.user_id)
        .with_for_update(key_share=True)
    )
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found")
    try:
        run = await ocr.start(
            db,
            document,
            model_id=body.model_id,
            scope=body.scope,
            origin="manual",
            requested_by=principal.user_id,
            now=now,
        )
    except ocr.OcrError as exc:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, exc.reason) from None
    await db.commit()
    await db.refresh(run)
    return OcrRunInfo.of(run)


@router.get(
    "/{document_id}/ocr",
    response_model=OcrRunInfo | None,
    responses={404: {"description": "Unknown document"}},
)
async def latest_ocr(
    document_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> OcrRunInfo | None:
    """The document's latest OCR run, or null."""
    try:
        await get_document(db, principal, document_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    run = await ocr.latest_run(db, document_id)
    return OcrRunInfo.of(run) if run is not None else None
