"""Transfer of approved documents to Paperless-ngx (ADR-0007, FR-44, FR-45, #29).

The export job is idempotent and acts on the document state:

- ``EXPORTING``: record the attempt (committed) **before** the upload, then upload exactly the
  approved revision. An attempt already recorded as ``uploading`` means an earlier run stopped
  in the middle: the document goes to ``RECONCILING`` and is never uploaded a second time.
- ``EXPORT_VERIFYING``: follow the Paperless-ngx task until it succeeds or fails.
- ``RECONCILING``: an unclear outcome. Check the task and search Paperless-ngx by checksum
  before the document may return to ``APPROVED`` for a new upload.

``COMPLETED`` is set only when Paperless-ngx reports the document (created, reported as a
duplicate, or found by checksum).
"""

import asyncio
import hashlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import structlog
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.documents.metadata import RevisionContent
from digarta.documents.models import (
    DocumentApproval,
    DocumentExport,
    DocumentRevision,
    ExportResult,
    ExportStatus,
)
from digarta.documents.service import DOCUMENT_LOCK, change_state
from digarta.documents.state import ErrorCode
from digarta.ingestion.filenames import sanitize_filename
from digarta.ingestion.models import Document, DocumentState
from digarta.jobs.enqueue import defer_in_transaction
from digarta.outbound.client import OutboundClient
from digarta.paperless.api import PaperlessError
from digarta.paperless.connections import decrypt_token
from digarta.paperless.models import PaperlessConnection, PaperlessInstance
from digarta.paperless.tags import TagError, ensure_tag
from digarta.paperless.upload import (
    TaskState,
    TaskStatus,
    UploadError,
    UploadOutcome,
    find_by_checksum,
    get_task,
    upload,
)
from digarta.storage.files import OriginalModifiedError, verify_original
from digarta.storage.layout import FileKind, StorageLayout

log = structlog.get_logger(__name__)

S = DocumentState
EXPORT_QUEUEING_LOCK: Final = "export:{id}"
EXPORT_STATES: Final = frozenset({S.EXPORTING, S.EXPORT_VERIFYING, S.RECONCILING})
# A task Paperless-ngx does not list this long after the upload is treated as lost.
TASK_MISSING_AFTER: Final = timedelta(minutes=15)
# Without a match by task or checksum this long after the attempt, the upload did not arrive.
ABSENT_AFTER: Final = timedelta(minutes=15)
# No final result this long after the attempt: give up waiting (a retry reconciles again).
STALLED_AFTER: Final = timedelta(hours=24)

Factory = async_sessionmaker[AsyncSession]


class ExportError(Exception):
    """``reason``: wrong_state, not_connected or conflict."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Fail(Exception):  # noqa: N818 - internal control flow
    def __init__(self, code: ErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


def poll_delay(elapsed: timedelta) -> int:
    """Seconds until the next check: often at first, then less often."""
    if elapsed < timedelta(minutes=2):
        return 10
    if elapsed < timedelta(minutes=15):
        return 30
    if elapsed < timedelta(hours=1):
        return 120
    return 600


async def enqueue(db: AsyncSession, document_id: uuid.UUID) -> None:
    """Enqueue the export job in the caller's transaction (a waiting job is not duplicated)."""
    from digarta.paperless.tasks import export_document  # tasks import this module

    try:
        async with db.begin_nested():
            await defer_in_transaction(
                db,
                export_document,
                queueing_lock=EXPORT_QUEUEING_LOCK.format(id=document_id),
                lock=DOCUMENT_LOCK.format(id=document_id),
                document_id=str(document_id),
            )
    except AlreadyEnqueued:
        pass


async def _valid_approval(
    db: AsyncSession, document: Document
) -> tuple[DocumentApproval, DocumentRevision]:
    row = (
        await db.execute(
            select(DocumentApproval, DocumentRevision)
            .join(DocumentRevision, DocumentRevision.id == DocumentApproval.revision_id)
            .where(
                DocumentApproval.document_id == document.id,
                DocumentApproval.invalidated_at.is_(None),
            )
        )
    ).one()
    approval, revision = row
    return approval, revision


async def start_export(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID, *, now: datetime
) -> Document:
    """APPROVED -> EXPORTING with the export job in the same transaction."""
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.owner_id == principal.user_id)
        .with_for_update(key_share=True)
    )
    if document is None:
        raise ObjectNotFoundError
    if document.state != S.APPROVED:
        raise ExportError("wrong_state")
    _, revision = await _valid_approval(db, document)
    connection = await db.scalar(
        select(PaperlessConnection.id).where(
            PaperlessConnection.user_id == principal.user_id,
            PaperlessConnection.instance_id == revision.instance_id,
        )
    )
    if connection is None:
        raise ExportError("not_connected")
    try:
        change_state(document, S.EXPORTING, now=now)
        await db.flush()  # a concurrent change fails here (optimistic version)
        await enqueue(db, document.id)
        await record_event(
            db,
            action="document.export",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="document",
            object_id=str(document.id),
            details={"revision": revision.number},
        )
        await db.commit()
    except StaleDataError:
        await db.rollback()
        raise ExportError("conflict") from None
    await db.refresh(document)
    return document


def export_file(layout: StorageLayout, document: Document) -> Path:
    """The file Paperless-ngx receives: the original PDF, or the body PDF of an e-mail."""
    if document.kind == FileKind.EML:
        return layout.derived_path(document.id, "body.pdf")
    return layout.original_path(document.id, FileKind.PDF)


def upload_filename(document: Document) -> str:
    """The user's file name with a ``.pdf`` ending (e-mails send their body PDF)."""
    stem = Path(sanitize_filename(document.original_filename) or "").stem.strip()[:120]
    return f"{stem or document.id}.pdf"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class _Target:
    base_url: str
    token: str


async def _target(
    db: AsyncSession, document: Document, revision: DocumentRevision, box: SecretBox | None
) -> _Target:
    row = (
        await db.execute(
            select(PaperlessConnection, PaperlessInstance.base_url)
            .join(PaperlessInstance)
            .where(
                PaperlessConnection.user_id == document.owner_id,
                PaperlessConnection.instance_id == revision.instance_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise _Fail(ErrorCode.NOT_CONNECTED)
    connection, base_url = row
    if box is None:
        raise _Fail(ErrorCode.TOKEN_UNREADABLE)
    try:
        return _Target(base_url=base_url, token=decrypt_token(box, connection))
    except DecryptionError:
        raise _Fail(ErrorCode.TOKEN_UNREADABLE) from None


async def _latest(db: AsyncSession, approval: DocumentApproval) -> DocumentExport | None:
    result: DocumentExport | None = await db.scalar(
        select(DocumentExport)
        .where(DocumentExport.approval_id == approval.id)
        .order_by(DocumentExport.started_at.desc(), DocumentExport.id.desc())
        .limit(1)
    )
    return result


@dataclass
class ExportRunner:
    """Runs one step of the export job; returns seconds until the next step, or ``None``."""

    factory: Factory
    box: SecretBox | None
    client: OutboundClient
    layout: StorageLayout
    now: Callable[[], datetime] = _now

    async def run(self, document_id: uuid.UUID) -> int | None:
        async with self.factory() as db:
            document = await db.get(Document, document_id)
            if document is None or DocumentState(document.state) not in EXPORT_STATES:
                return None
            approval, revision = await _valid_approval(db, document)
            export = await _latest(db, approval)
            try:
                match DocumentState(document.state):
                    case S.EXPORTING:
                        return await self._export(db, document, approval, revision, export)
                    case S.EXPORT_VERIFYING if export is not None:
                        return await self._verify(db, document, revision, export)
                    case S.EXPORT_VERIFYING:  # no attempt recorded: never trust, reconcile
                        change_state(document, S.RECONCILING, now=self.now())
                        await db.commit()
                        return 0
                    case _:
                        return await self._reconcile(db, document, revision, export)
            except _Fail as exc:
                await self._fail(db, document, export, exc.code)
                return None

    async def _fail(
        self,
        db: AsyncSession,
        document: Document,
        export: DocumentExport | None,
        code: ErrorCode,
    ) -> None:
        now = self.now()
        if export is not None and export.status not in {
            ExportStatus.COMPLETED,
            ExportStatus.FAILED,
        }:
            export.status = ExportStatus.FAILED.value
            export.error_code = code.value
            export.finished_at = now
        change_state(document, S.FAILED, now=now, error_code=code)
        await db.commit()

    async def _complete(
        self,
        db: AsyncSession,
        document: Document,
        export: DocumentExport,
        paperless_id: int,
        result: ExportResult,
    ) -> None:
        now = self.now()
        export.status = ExportStatus.COMPLETED.value
        export.result = result.value
        export.paperless_document_id = paperless_id
        export.finished_at = now
        document.paperless_document_id = paperless_id
        document.export_result = result.value
        change_state(document, S.COMPLETED, now=now)
        await record_event(
            db,
            action="document.export.complete",
            outcome=Outcome.SUCCESS,
            object_type="document",
            object_id=str(document.id),
            details={"reason": result.value},
        )
        await db.commit()

    async def _export(
        self,
        db: AsyncSession,
        document: Document,
        approval: DocumentApproval,
        revision: DocumentRevision,
        export: DocumentExport | None,
    ) -> int | None:
        if export is not None and export.status == ExportStatus.UPLOADING:
            # An earlier run stopped during the upload: it may have arrived. Never upload again.
            export.status = ExportStatus.RECONCILING.value
            change_state(document, S.RECONCILING, now=self.now())
            await db.commit()
            return 0
        try:
            await verify_original(
                self.layout, document.id, FileKind(document.kind), approval.sha256
            )
        except OriginalModifiedError:
            raise _Fail(ErrorCode.ORIGINAL_MODIFIED) from None
        target = await _target(db, document, revision, self.box)
        content = await self._with_default_tag(
            db, revision, RevisionContent.model_validate(revision.content), target
        )
        path = export_file(self.layout, document)
        record = DocumentExport(
            id=uuid.uuid7(),
            document_id=document.id,
            approval_id=approval.id,
            instance_id=revision.instance_id,
            upload_sha256=await asyncio.to_thread(_sha256, path),
            status=ExportStatus.UPLOADING.value,
            started_at=self.now(),
        )
        db.add(record)
        await db.commit()  # the attempt exists before anything is sent

        filename = upload_filename(document)
        try:
            task_id = await upload(
                self.client, target.base_url, target.token, path, filename, content
            )
        except UploadError as exc:
            await log.awarning(
                "export upload failed",
                document_id=str(document.id),
                outcome=exc.outcome.value,
                error_code=exc.code,
            )
            if exc.outcome is UploadOutcome.UNCLEAR:
                record.status = ExportStatus.RECONCILING.value
                record.error_code = exc.code
                change_state(document, S.RECONCILING, now=self.now())
                await db.commit()
                return poll_delay(timedelta())
            code = (
                ErrorCode.PAPERLESS_REJECTED
                if exc.outcome is UploadOutcome.REJECTED
                else ErrorCode.PAPERLESS_UNAVAILABLE
            )
            # Definitely not stored: a later reconciliation may allow a new upload at once.
            record.status = ExportStatus.FAILED.value
            record.error_code = exc.code
            record.finished_at = self.now()
            raise _Fail(code) from None
        record.status = ExportStatus.UPLOADED.value
        record.task_id = task_id
        record.uploaded_at = self.now()
        change_state(document, S.EXPORT_VERIFYING, now=self.now())
        await db.commit()
        return poll_delay(timedelta())

    async def _with_default_tag(
        self,
        db: AsyncSession,
        revision: DocumentRevision,
        content: RevisionContent,
        target: _Target,
    ) -> RevisionContent:
        """Add the instance's default tag (0.7.0, ADR-0020), checked right before the upload;
        without a configured tag nothing changes. Other tags and metadata stay as approved."""
        instance = await db.get(PaperlessInstance, revision.instance_id)
        if instance is None or not instance.default_tag_enabled:
            return content
        try:
            tag = await ensure_tag(
                db,
                self.client,
                instance_id=instance.id,
                base_url=target.base_url,
                token=target.token,
                name=instance.default_tag_name or "",
            )
        except TagError as exc:
            code = {
                "default_tag_forbidden": ErrorCode.DEFAULT_TAG_FORBIDDEN,
                "default_tag_ambiguous": ErrorCode.DEFAULT_TAG_AMBIGUOUS,
                "default_tag_invalid": ErrorCode.DEFAULT_TAG_INVALID,
                "token_rejected": ErrorCode.PAPERLESS_REJECTED,
            }.get(exc.code, ErrorCode.PAPERLESS_UNAVAILABLE)
            raise _Fail(code) from None
        if tag in content.tags:
            return content
        return content.model_copy(update={"tags": sorted({*content.tags, tag})})

    async def _task_outcome(
        self,
        db: AsyncSession,
        document: Document,
        export: DocumentExport,
        task: TaskState,
    ) -> bool:
        """Finish the export if the task has a final result; ``True`` if it did."""
        if task.status is TaskStatus.SUCCESS and task.document_id is not None:
            await self._complete(db, document, export, task.document_id, ExportResult.CREATED)
            return True
        if task.status is TaskStatus.FAILURE and task.duplicate_of is not None:
            await self._complete(
                db, document, export, task.duplicate_of, ExportResult.ALREADY_PRESENT
            )
            return True
        if task.status in {TaskStatus.FAILURE, TaskStatus.REVOKED}:
            raise _Fail(ErrorCode.PAPERLESS_CONSUMPTION_FAILED)
        return False

    async def _verify(
        self,
        db: AsyncSession,
        document: Document,
        revision: DocumentRevision,
        export: DocumentExport,
    ) -> int | None:
        target = await _target(db, document, revision, self.box)
        elapsed = self.now() - (export.uploaded_at or export.started_at)
        try:
            task = await get_task(self.client, target.base_url, target.token, export.task_id or "")
        except PaperlessError:
            task = None
            if elapsed < STALLED_AFTER:
                return poll_delay(elapsed)
        if task is not None and await self._task_outcome(db, document, export, task):
            return None
        if elapsed >= STALLED_AFTER:
            raise _Fail(ErrorCode.EXPORT_STALLED)
        if task is None and elapsed >= TASK_MISSING_AFTER:
            export.status = ExportStatus.RECONCILING.value
            change_state(document, S.RECONCILING, now=self.now())
            await db.commit()
            return 0
        return poll_delay(elapsed)

    async def _reconcile(
        self,
        db: AsyncSession,
        document: Document,
        revision: DocumentRevision,
        export: DocumentExport | None,
    ) -> int | None:
        if export is None:  # nothing was ever uploaded for this approval
            await self._absent(db, document, None)
            return None
        target = await _target(db, document, revision, self.box)
        elapsed = self.now() - export.started_at
        try:
            if export.task_id:
                task = await get_task(self.client, target.base_url, target.token, export.task_id)
                if task is not None and task.status in {TaskStatus.PENDING, TaskStatus.STARTED}:
                    export.status = ExportStatus.UPLOADED.value
                    change_state(document, S.EXPORT_VERIFYING, now=self.now())
                    await db.commit()
                    return poll_delay(elapsed)
                # A success without a document ID is looked up by checksum below.
                if task is not None and (
                    task.status is not TaskStatus.SUCCESS or task.document_id is not None
                ):
                    try:
                        await self._task_outcome(db, document, export, task)  # final here
                    except _Fail:  # consumption failed: the file is not in Paperless-ngx
                        await self._absent(db, document, export)
                    return None
            found = await find_by_checksum(
                self.client, target.base_url, target.token, export.upload_sha256
            )
        except PaperlessError:
            if elapsed >= STALLED_AFTER:
                raise _Fail(ErrorCode.EXPORT_STALLED) from None
            return poll_delay(elapsed)
        if found is not None:
            await self._complete(db, document, export, found, ExportResult.FOUND_BY_CHECKSUM)
            return None
        definitely_not_stored = export.status == ExportStatus.FAILED
        if definitely_not_stored or elapsed >= ABSENT_AFTER:
            await self._absent(db, document, export)
            return None
        return poll_delay(elapsed)

    async def _absent(
        self, db: AsyncSession, document: Document, export: DocumentExport | None
    ) -> None:
        """Proven not in Paperless-ngx: back to APPROVED, a new upload is allowed."""
        now = self.now()
        if export is not None and export.status != ExportStatus.FAILED:
            export.status = ExportStatus.FAILED.value
            export.error_code = export.error_code or "not_found"
            export.finished_at = now
        change_state(document, S.APPROVED, now=now)
        await db.commit()
        await log.ainfo("export not found in paperless", document_id=str(document.id))


async def requeue_lost(factory: Factory) -> int:
    """Enqueue the export job for export states without a waiting or running job."""
    from sqlalchemy import text

    active = text(
        "SELECT 1 FROM procrastinate_jobs WHERE task_name = 'export_document' "
        "AND status IN ('todo', 'doing') AND args->>'document_id' = :document_id LIMIT 1"
    )
    requeued = 0
    async with factory() as db:
        ids = list(
            await db.scalars(
                select(Document.id).where(Document.state.in_([s.value for s in EXPORT_STATES]))
            )
        )
        for document_id in ids:
            if await db.scalar(active, {"document_id": str(document_id)}) is None:
                await enqueue(db, document_id)
                requeued += 1
        await db.commit()
    return requeued
