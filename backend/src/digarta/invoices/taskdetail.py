"""The task detail view (0.6.5, ADR-0017): one Paperless-ngx document, live, editable.

Access as in ``editing.context`` with ``exported``: a document in the user's own cache, or one
the user transferred with DIGARTA, always through the user's own connection and token. Every
change goes through ``editing.save_document`` (only changed fields, conflict check on
``modified``). "Done" and "reopen" set the task field in the same PATCH as pending form changes.
Nothing here calls an AI provider; document contents stay between DIGARTA and Paperless-ngx.
"""

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai.models import SystemSettings
from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import SecretBox
from digarta.documents.metadata import CustomFieldValue
from digarta.invoices import editing, history
from digarta.invoices.editing import Context, Current, DocumentChanges, InvoiceEditError
from digarta.invoices.listing import is_invoice
from digarta.invoices.models import InvoiceDocument
from digarta.invoices.sync import is_configured, request_sync
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import (
    MAX_DOCUMENT_BYTES,
    PaperlessError,
    get_file,
    get_image,
    image_type,
    is_pdf,
)
from digarta.paperless.models import PaperlessInstance


class Preview(StrEnum):
    THUMBNAIL = "thumbnail"  # DIGARTA fetches the thumbnail with the user's token
    LINK = "link"  # only the link to the document in Paperless-ngx


async def preview_mode(db: AsyncSession) -> Preview:
    value = await db.scalar(select(SystemSettings.task_preview))
    return Preview.LINK if value == Preview.LINK.value else Preview.THUMBNAIL


async def set_preview_mode(
    db: AsyncSession, principal: Principal, value: Preview, *, now: datetime
) -> Preview:
    settings = await db.get_one(SystemSettings, 1)
    if settings.task_preview != value.value:
        await record_event(
            db,
            action="task.preview.update",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="system_settings",
            object_id="1",
            details={"target": value.value},
        )
        settings.task_preview = value.value
        settings.updated_at, settings.updated_by = now, principal.user_id
        await db.commit()
    return value


@dataclass(frozen=True)
class TaskDetail:
    instance: PaperlessInstance
    paperless_id: int
    modified: str
    title: str
    created: dt.date | None
    correspondent: int | None
    document_type: int | None
    tags: list[int]
    archive_serial_number: int | None
    added: datetime | None
    custom_fields: list[dict[str, object]]  # the values DIGARTA can show and edit
    locked_fields: list[int]  # set, but not shown (too long for DIGARTA); kept unchanged
    task_field: int | None
    due_field: int | None
    is_invoice: bool
    is_open: bool  # the task field is true
    preview: Preview


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _added(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _detail(ctx: Context, current: Current, preview: Preview) -> TaskDetail:
    raw, item = current.raw, current.item
    shown = item["custom_fields"] if isinstance(item["custom_fields"], list) else []
    shown_ids = {int(str(f["field"])) for f in shown}
    values = editing.raw_fields(raw)
    settings = ctx.settings
    task_field = settings.task_field_id if settings else None
    document_type = _int(raw.get("document_type"))
    tags = raw.get("tags")
    title = raw.get("title")
    created = item["created"]
    return TaskDetail(
        instance=ctx.instance,
        paperless_id=int(str(item["paperless_id"])),
        modified=current.modified,
        # The title exactly as stored, so an unchanged title is never rewritten.
        title=title if isinstance(title, str) else str(item["title"]),
        created=created if isinstance(created, dt.date) else None,
        correspondent=_int(raw.get("correspondent")),
        document_type=document_type,
        tags=[t for t in tags if _int(t) is not None] if isinstance(tags, list) else [],
        archive_serial_number=_int(raw.get("archive_serial_number")),
        added=_added(raw.get("added")),
        custom_fields=list(shown),
        locked_fields=sorted(set(values) - shown_ids),
        task_field=task_field,
        due_field=settings.due_on_field_id if settings else None,
        is_invoice=bool(settings and is_invoice(settings, document_type, list(shown))),
        is_open=task_field is not None and values.get(task_field) is True,
        preview=preview,
    )


async def load(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> TaskDetail:
    """The document as Paperless-ngx has it now (one request to Paperless-ngx)."""
    ctx = await editing.context(
        db, principal.user_id, instance_id, paperless_id, box, exported=True
    )
    current = await editing.fetch_current(client, ctx, paperless_id, editing.DOCUMENT_FIELDS)
    # 0.7.0: keeps the title of done tasks in the list current (also for imported ones).
    await history.refresh(
        db, ctx.connection.id, paperless_id, history.Snapshot.of(current.item), datetime.now(UTC)
    )
    return _detail(ctx, current, await preview_mode(db))


@dataclass(frozen=True)
class TaskChanges:
    """The whole form. ``task``: None leaves the task field alone, False is "done", True
    "reopen"; it wins over a task field value in ``custom_fields``."""

    title: str
    created: dt.date | None
    correspondent: int | None
    document_type: int | None
    tags: Sequence[int]
    archive_serial_number: int | None
    custom_fields: Sequence[CustomFieldValue]
    task: bool | None = None


async def save(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    changes: TaskChanges,
    *,
    modified: str,
    box: SecretBox | None,
    client: OutboundClient,
    now: datetime,
) -> tuple[TaskDetail, int]:
    """Write the form (and done/reopen) in one PATCH; returns the new state and the number of
    changed fields (0: nothing was sent)."""
    ctx = await editing.context(
        db, principal.user_id, instance_id, paperless_id, box, exported=True
    )
    task_field = ctx.settings.task_field_id if ctx.settings else None
    fields = list(changes.custom_fields)
    if changes.task is not None:
        if task_field is None:
            raise InvoiceEditError("not_configured")
        fields = [f for f in fields if f.field != task_field]
        fields.append(CustomFieldValue(field=task_field, value=changes.task))
    due_field = ctx.settings.due_on_field_id if ctx.settings else None
    track = task_field is not None and (
        changes.task is not None
        or any(f.field == task_field and f.value is True for f in changes.custom_fields)
        or await history.tracked(db, ctx.connection.id, paperless_id)
    )
    connection_id = ctx.connection.id  # still known after a rollback
    try:
        saved = await _save(db, principal, ctx, paperless_id, changes, fields, modified, client)
    except InvoiceEditError as exc:
        if track:  # a failed attempt is history too, but never changes the status
            await db.rollback()
            event = (
                history.Event.EDITED
                if changes.task is None
                else history.Event.DONE
                if changes.task is False
                else history.Event.REOPENED
            )
            await history.record(
                db, connection_id, paperless_id, event,
                now=now, actor=principal.user_id, error=exc.reason,
            )  # fmt: skip
            await db.commit()
        raise
    if track and saved.fields:
        await _history(db, ctx, paperless_id, saved, task_field, due_field, principal, now)
        await db.commit()
    if saved.changed and is_configured(ctx.settings):
        cached = await db.scalar(
            select(
                exists().where(
                    InvoiceDocument.connection_id == ctx.connection.id,
                    InvoiceDocument.paperless_id == paperless_id,
                )
            )
        )
        if not cached:  # e.g. a transferred document that just became a task
            await request_sync(db, ctx.connection.id, now=now)
            await db.commit()
    return _detail(ctx, saved.current, await preview_mode(db)), saved.changed


async def _history(
    db: AsyncSession,
    ctx: Context,
    paperless_id: int,
    saved: editing.Saved,
    task_field: int | None,
    due_field: int | None,
    principal: Principal,
    now: datetime,
) -> None:
    """Events of a successful save (0.7.0, ADR-0021): field names only."""
    snapshot = history.Snapshot.of(saved.current.item)
    names = set(saved.fields)

    async def add(event: history.Event, fields: Sequence[str] = ()) -> None:
        await history.record(
            db,
            ctx.connection.id,
            paperless_id,
            event,
            now=now,
            actor=principal.user_id,
            fields=fields,
            snapshot=snapshot,
        )

    if task_field is not None and f"custom_fields.{task_field}" in names:
        names.discard(f"custom_fields.{task_field}")
        is_open = editing.raw_fields(saved.current.raw).get(task_field) is True
        await add(history.Event.REOPENED if is_open else history.Event.DONE)
    if due_field is not None and f"custom_fields.{due_field}" in names:
        names.discard(f"custom_fields.{due_field}")
        await add(history.Event.DUE_CHANGED)
    if names:
        await add(history.Event.EDITED, sorted(names))


async def _save(
    db: AsyncSession,
    principal: Principal,
    ctx: Context,
    paperless_id: int,
    changes: TaskChanges,
    fields: list[CustomFieldValue],
    modified: str,
    client: OutboundClient,
) -> editing.Saved:
    return await editing.save_document(
        db,
        principal,
        ctx,
        paperless_id,
        DocumentChanges(
            values={
                "title": changes.title,
                "created": changes.created,
                "correspondent": changes.correspondent,
                "document_type": changes.document_type,
                "tags": list(changes.tags),
                "archive_serial_number": changes.archive_serial_number,
            },
            custom_fields=fields,
            replace_fields=True,
        ),
        modified=modified,
        client=client,
        action="paperless_document.update",
    )


@dataclass(frozen=True)
class Thumbnail:
    body: bytes
    media_type: str


async def thumbnail(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> Thumbnail:
    """The Paperless-ngx thumbnail, only if admins chose thumbnails; nothing is stored."""
    if await preview_mode(db) is not Preview.THUMBNAIL:
        raise ObjectNotFoundError
    ctx = await editing.context(
        db, principal.user_id, instance_id, paperless_id, box, exported=True
    )
    try:
        body = await get_image(
            client, ctx.instance.base_url, f"documents/{paperless_id}/thumb/", ctx.token
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    media_type = image_type(body)
    if media_type is None:
        raise InvoiceEditError(OutboundErrorCode.INVALID_RESPONSE.value)
    return Thumbnail(body=body, media_type=media_type)


UNSUPPORTED_FORMAT: Final = "unsupported_format"


async def document_pdf(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> bytes:
    """The document as PDF for the invoice view (0.10.0); nothing is stored.

    Paperless-ngx answers ``/preview/`` with the archived PDF, or the original if there is
    none. Same rules as the thumbnail: only if admins allow previews through DIGARTA, only a
    document in the user's own cache, always with the user's own token. Anything but a PDF is
    ``unsupported_format``.
    """
    if await preview_mode(db) is not Preview.THUMBNAIL:
        raise ObjectNotFoundError
    ctx = await editing.context(db, principal.user_id, instance_id, paperless_id, box)
    try:
        body = await get_file(
            client,
            ctx.instance.base_url,
            f"documents/{paperless_id}/preview/",
            ctx.token,
            max_bytes=MAX_DOCUMENT_BYTES,
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    if not is_pdf(body):
        raise InvoiceEditError(UNSUPPORTED_FORMAT)
    return body
