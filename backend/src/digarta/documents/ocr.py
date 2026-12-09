"""Text recognition with OCR models (0.8.0, ADR-0023).

An admin marks models with image input as OCR models (for example in LM Studio on a Mac or at
an LLM host, OpenAI-compatible, or in Ollama). A user, or an automation of the owner, asks one
of them to recognise the text of a PDF document's pages: only the pages without a text layer
("missing") or all pages ("all"). DIGARTA renders each page to an image in the sandbox and
sends it to the model, one page at a time.

Privacy (ADR-0014) is decided before every page with the same central check as for AI
suggestions (``ai_denial``): model and provider enabled, external switch, model class against
the document's class, read fresh each time. A refusal sends nothing, and no other model is tried.

The recognised text is untrusted. It is cleaned, limited and stored per page in
``document_ocr_pages``; it takes precedence over the page's native or Tesseract text, which
stays unchanged in ``document_texts``. The original file is never changed.
"""

import secrets
import shutil
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

import structlog
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.models import AIModel, AIProviderRecord
from digarta.ai.provider import AIError, OcrRequest
from digarta.audit.service import Outcome, record_event
from digarta.core.config import Settings
from digarta.core.crypto import SecretBox
from digarta.documents.service import DOCUMENT_LOCK
from digarta.ingestion.models import Document, DocumentState
from digarta.jobs.enqueue import defer_in_transaction
from digarta.outbound.client import OutboundClient
from digarta.processing.models import DocumentOcrPage, DocumentText, OcrRun, OcrRunStatus
from digarta.processing.runner import ExtractionError, render_pages
from digarta.storage.layout import FileKind, StorageLayout

log = structlog.get_logger()
S = DocumentState
Factory = async_sessionmaker[AsyncSession]

OCR_QUEUEING_LOCK: Final = "ocr-model:{id}"
MAX_PAGE_CHARS: Final = 50_000
STATES: Final = frozenset({S.READY_FOR_ANALYSIS, S.REVIEW_REQUIRED})
ACTIVE: Final = (OcrRunStatus.QUEUED.value, OcrRunStatus.RUNNING.value)
SCOPES: Final = ("missing", "all")
# A run still queued or running after this long was interrupted (worker stopped or restarted).
STALE_AFTER: Final = timedelta(hours=6)
# AI error codes -> what the run reports (no provider text).
_ERRORS: Final = {
    "unreachable": "ocr_unavailable",
    "target_blocked": "ocr_unavailable",
    "https_required": "ocr_unavailable",
    "timeout": "ocr_timeout",
    "key_rejected": "ocr_rejected",
    "model_not_found": "ocr_rejected",
    "rejected": "ocr_rejected",
    "rate_limited": "ocr_rejected",
    "context_too_long": "ocr_rejected",
    "invalid_response": "ocr_invalid_output",
    "output_truncated": "ocr_output_truncated",
}


class OcrError(Exception):
    """Why an OCR run cannot start; the reason is shown to the user."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _now() -> datetime:
    return datetime.now(UTC)


def clean_text(text: str) -> str:
    """Untrusted model output as page text: no NUL or other control characters except line
    breaks and tabs, normalised line ends, limited length."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kept = "".join(c for c in text if c in "\n\t" or (c.isprintable() or c == " "))
    return kept.strip()[:MAX_PAGE_CHARS]


async def ocr_models(db: AsyncSession) -> Sequence[tuple[AIModel, AIProviderRecord]]:
    """OCR models a user may choose now (enabled, provider enabled, external switch)."""
    return [(m, p) for m, p in await admin.available_models(db, text=False) if m.ocr_enabled]


async def pages_for(db: AsyncSession, document_id: uuid.UUID, scope: str) -> list[int]:
    """``missing``: pages without a text layer (Tesseract had to recognise them); ``all``."""
    rows = (
        await db.execute(
            select(DocumentText.page, DocumentText.source)
            .where(DocumentText.document_id == document_id)
            .order_by(DocumentText.page)
        )
    ).all()
    return [page for page, source in rows if scope == "all" or source != "native"]


async def active_run(db: AsyncSession, document_id: uuid.UUID) -> OcrRun | None:
    """The queued or running run. One that is older than ``STALE_AFTER`` was interrupted (the
    worker stopped): it is marked failed in the caller's transaction and blocks nothing."""
    run = await db.scalar(
        select(OcrRun)
        .where(OcrRun.document_id == document_id, OcrRun.status.in_(ACTIVE))
        .order_by(OcrRun.created_at.desc())
        .limit(1)
    )
    if run is not None and run.created_at < _now() - STALE_AFTER:
        run.status, run.error_code, run.finished_at = "failed", "ocr_interrupted", _now()
        return None
    return run


async def latest_run(db: AsyncSession, document_id: uuid.UUID) -> OcrRun | None:
    return await db.scalar(
        select(OcrRun)
        .where(OcrRun.document_id == document_id)
        .order_by(OcrRun.created_at.desc())
        .limit(1)
    )


async def start(
    db: AsyncSession,
    document: Document,
    *,
    model_id: uuid.UUID,
    scope: str,
    origin: str,
    requested_by: uuid.UUID | None,
    now: datetime,
) -> OcrRun:
    """Check everything and enqueue the run, in the caller's transaction (not committed)."""
    from digarta.documents import suggestions  # suggestions import this module

    if scope not in SCOPES:
        raise OcrError("invalid_scope")
    if document.kind != FileKind.PDF.value or document.purged_at is not None:
        raise OcrError("not_pdf")
    if S(document.state) not in STATES:
        raise OcrError("wrong_state")
    model = await db.get(AIModel, model_id)
    if model is None or not model.ocr_enabled:
        raise OcrError("model_unavailable")
    denial = await suggestions.ai_denial(db, model_id, document.id, purpose="ocr")
    if denial is not None:
        await suggestions.audit_denial(db, document.owner_id, document.id, model_id, denial)
        raise OcrError(denial)
    if await active_run(db, document.id) is not None:
        raise OcrError("ocr_running")
    pages = await pages_for(db, document.id, scope)
    if not pages:
        raise OcrError("nothing_to_recognise")
    run = OcrRun(
        document_id=document.id,
        model_id=model_id,
        requested_by=requested_by,
        scope=scope,
        origin=origin,
        status=OcrRunStatus.QUEUED.value,
        pages_total=len(pages),
        pages_done=0,
        created_at=now,
    )
    db.add(run)
    await db.flush()
    from digarta.documents.ocr_tasks import ocr_document  # the task module imports this one

    try:
        async with db.begin_nested():
            await defer_in_transaction(
                db,
                ocr_document,
                queueing_lock=OCR_QUEUEING_LOCK.format(id=document.id),
                lock=DOCUMENT_LOCK.format(id=document.id),
                run_id=str(run.id),
            )
    except AlreadyEnqueued:
        raise OcrError("ocr_running") from None
    await record_event(
        db,
        action="document.ocr_requested",
        outcome=Outcome.SUCCESS,
        actor_user_id=requested_by or document.owner_id,
        object_type="document",
        object_id=str(document.id),
        details={"model": model.name[:200], "scope": scope, "count": len(pages)},
    )
    return run


async def effective_pages(db: AsyncSession, document_id: uuid.UUID) -> list[tuple[int, str, str]]:
    """``(page, source, text)`` per page: the OCR model's text where there is one
    (source ``ocr_model``), otherwise the native or Tesseract text."""
    base = {
        page: (source, text)
        for page, source, text in (
            await db.execute(
                select(DocumentText.page, DocumentText.source, DocumentText.text).where(
                    DocumentText.document_id == document_id
                )
            )
        ).all()
    }
    for page, text in (
        await db.execute(
            select(DocumentOcrPage.page, DocumentOcrPage.text).where(
                DocumentOcrPage.document_id == document_id
            )
        )
    ).all():
        base[page] = ("ocr_model", text)
    return [(page, *base[page]) for page in sorted(base)]


async def page_texts(db: AsyncSession, document_id: uuid.UUID) -> list[str]:
    """The text per page in order, as AI suggestions, the chat and rules read it."""
    return [text for _, _, text in await effective_pages(db, document_id)]


@dataclass
class OcrRunner:
    """Runs one OCR request (job ``ocr_document``, queue ``ocr``)."""

    factory: Factory
    box: SecretBox | None
    client: OutboundClient
    settings: Settings
    now: Callable[[], datetime] = _now

    async def run(self, run_id: uuid.UUID) -> None:
        async with self.factory() as db:
            run = await db.get(OcrRun, run_id, with_for_update=True)
            if run is None or run.status != OcrRunStatus.QUEUED.value:
                return  # done by an earlier delivery
            document = await db.get(Document, run.document_id)
            if document is None:
                return
            run.status = OcrRunStatus.RUNNING.value
            pages = await pages_for(db, document.id, run.scope)
            document_id, owner_id, model_id = document.id, document.owner_id, run.model_id
            await db.commit()

        layout = StorageLayout(self.settings.data_dir)
        work_dir = layout.tmp / f"ocr-{secrets.token_hex(8)}"
        work_dir.mkdir(mode=0o700)
        status, error, done = OcrRunStatus.DONE, None, 0
        try:
            try:
                images = await render_pages(
                    layout.original_path(document_id, FileKind.PDF), work_dir, self.settings, pages
                )
            except ExtractionError as exc:
                images, status, error = [], OcrRunStatus.FAILED, exc.code
            for page, image in images:
                data = image.read_bytes()
                outcome = await self._page(document_id, owner_id, model_id, page, data)
                image.unlink(missing_ok=True)
                if outcome is None:
                    done += 1
                    continue
                status, error = outcome
                break
            if error is None and done < len(pages):
                status, error = OcrRunStatus.FAILED, "pdf_invalid"  # pages could not be rendered
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
        if error is not None and done and status is not OcrRunStatus.REFUSED:
            status = OcrRunStatus.PARTIAL
        await self._finish(run_id, status, error, done)

    async def _page(
        self,
        document_id: uuid.UUID,
        owner_id: uuid.UUID,
        model_id: uuid.UUID | None,
        page: int,
        image: bytes,
    ) -> tuple[OcrRunStatus, str] | None:
        """Recognise one page; None if stored, else the run's status and error code."""
        from digarta.documents import suggestions

        async with self.factory() as db:
            if model_id is None:
                return OcrRunStatus.REFUSED, "model_unavailable"
            # The central policy, read fresh before every page (ADR-0014): nothing is sent
            # once the class, the model or the switch no longer allow it.
            denial = await suggestions.ai_denial(db, model_id, document_id, purpose="ocr")
            row = await suggestions.model_row(db, model_id)
            if denial is not None or row is None:
                await suggestions.audit_denial(db, owner_id, document_id, model_id, denial or "")
                return OcrRunStatus.REFUSED, denial or "model_unavailable"
            model, provider_record = row
            try:
                provider = admin.provider_for(provider_record, self.box, self.client)
            except admin.AdminError:
                return OcrRunStatus.FAILED, "ocr_unavailable"
            request = OcrRequest(
                model=model.name,
                image_png=image,
                max_output_tokens=model.max_output_tokens,
                timeout_seconds=model.timeout_seconds,
            )
        try:
            text = clean_text(await provider.recognize_text(request))
        except AIError as exc:
            await log.awarning(
                "ocr page failed", document_id=str(document_id), page=page, error=exc.code.value
            )
            return OcrRunStatus.FAILED, _ERRORS.get(exc.code.value, "ocr_unavailable")
        async with self.factory() as db:
            statement = insert(DocumentOcrPage).values(
                document_id=document_id,
                page=page,
                model_id=model_id,
                text=text,
                created_at=self.now(),
            )
            await db.execute(
                statement.on_conflict_do_update(
                    index_elements=[DocumentOcrPage.document_id, DocumentOcrPage.page],
                    set_={"model_id": model_id, "text": text, "created_at": self.now()},
                )
            )
            run_row = await db.scalar(
                select(OcrRun).where(
                    OcrRun.document_id == document_id, OcrRun.status == OcrRunStatus.RUNNING.value
                )
            )
            if run_row is not None:
                run_row.pages_done += 1
            await db.commit()
        return None

    async def _finish(
        self, run_id: uuid.UUID, status: OcrRunStatus, error: str | None, done: int
    ) -> None:
        from digarta.rules import runner as automation

        async with self.factory() as db:
            run = await db.get(OcrRun, run_id, with_for_update=True)
            if run is None:
                return
            run.status, run.error_code = status.value, error
            run.pages_done, run.finished_at = done, self.now()
            document = await db.get(Document, run.document_id)
            await record_event(
                db,
                action="document.ocr",
                outcome=Outcome.SUCCESS if status is OcrRunStatus.DONE else Outcome.FAILURE,
                actor_user_id=run.requested_by,
                object_type="document",
                object_id=str(run.document_id),
                details={"count": done, "failed": run.pages_total - done, "error_code": error},
            )
            if document is not None and run.origin == "automation":
                await automation.after_ocr(db, document.id, status.value, error, self.now())
            await db.commit()
