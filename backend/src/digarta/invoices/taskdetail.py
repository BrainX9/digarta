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
from datetime import datetime
from enum import StrEnum

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai.models import SystemSettings
from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import SecretBox
from digarta.documents.metadata import CustomFieldValue
from digarta.invoices import editing
from digarta.invoices.editing import Context, Current, DocumentChanges, InvoiceEditError
from digarta.invoices.models import InvoiceDocument
from digarta.invoices.sync import is_configured, request_sync
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, get_image, image_type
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
        is_invoice=bool(
            settings and document_type is not None and document_type in settings.document_type_ids
        ),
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
    saved = await editing.save_document(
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
