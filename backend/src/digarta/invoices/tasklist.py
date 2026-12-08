"""The task list (0.6.0, ADR-0015): documents that still need an action.

A row is shown if its task field is true, or, when the user wants it, if it is an open invoice.
Both come from the same per-connection cache, so a document that is both appears once.
Completing a task sets only the task field to false in Paperless-ngx; nothing else changes.
"""

import datetime as dt
import math
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.principal import Principal
from digarta.core.crypto import SecretBox
from digarta.invoices import editing, history
from digarta.invoices.editing import InvoiceEditError
from digarta.invoices.listing import (
    PAGE_SIZES,
    DueFilter,
    InvoiceRow,
    Named,
    PaidFilter,
    SortOrder,
    _filter,
    _options,
    _sort_key_created,
    _sort_key_due,
    all_rows,
)
from digarta.invoices.models import InvoiceDocument, InvoiceSettings
from digarta.invoices.sync import parse_document
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, send_json
from digarta.users.models import User


class TaskKind(StrEnum):
    TASK = "task"  # marked as a task only
    INVOICE = "invoice"  # an open invoice only
    BOTH = "both"  # marked as a task and an open invoice


class TaskStatus(StrEnum):
    """0.7.0 (ADR-0021): which tasks the list shows."""

    OPEN = "open"
    DONE = "done"
    ALL = "all"


@dataclass
class TaskPage:
    items: list[tuple[InvoiceRow, TaskKind]]
    total: int
    page: int
    page_size: int
    correspondents: list[Named] = field(default_factory=list)
    document_types: list[Named] = field(default_factory=list)
    # Done tasks of this page: (instance, Paperless-ngx ID) -> when (None: not known).
    done: dict[tuple[uuid.UUID, int], datetime | None] = field(default_factory=dict)


def kind(row: InvoiceRow, *, show_invoices: bool) -> TaskKind | None:
    """The filter table of ADR-0015: None means the row is not in the task list."""
    open_invoice = row.invoice and not row.paid
    if row.task:
        return TaskKind.BOTH if open_invoice else TaskKind.TASK
    if open_invoice and show_invoices:
        return TaskKind.INVOICE
    return None


async def list_tasks(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    show_invoices: bool = True,
    correspondent_id: int | None = None,
    document_type_id: int | None = None,
    instance_id: uuid.UUID | None = None,
    sort: SortOrder = SortOrder.CREATED,
    page: int = 1,
    page_size: int = PAGE_SIZES[0],
    today: dt.date | None = None,
    status: TaskStatus = TaskStatus.OPEN,
) -> TaskPage:
    current = [
        r
        for r in await all_rows(db, user_id, today or dt.datetime.now(dt.UTC).date())
        if kind(r, show_invoices=show_invoices) is not None
    ]
    done = await done_rows(db, user_id) if status is not TaskStatus.OPEN else {}
    if status is TaskStatus.DONE:
        everything = [row for row, _ in done.values()]
    else:
        everything = list(current)
        if status is TaskStatus.ALL:
            shown = {(r.instance_id, r.paperless_id) for r in current}
            everything += [row for key, (row, _) in done.items() if key not in shown]
    rows = _filter(
        everything,
        correspondent_id=correspondent_id,
        document_type_id=document_type_id,
        instance_id=instance_id,
        paid=PaidFilter.ALL,
        due=DueFilter.ALL,
    )
    rows.sort(key=_sort_key_due if sort is SortOrder.DUE else _sort_key_created)
    pages = max(1, math.ceil(len(rows) / page_size))
    page = min(max(page, 1), pages)
    page_rows = rows[(page - 1) * page_size : page * page_size]
    done_keys = {
        key for key in done if key not in {(r.instance_id, r.paperless_id) for r in current}
    }
    if status is TaskStatus.DONE:
        done_keys = set(done)
    return TaskPage(
        items=[(r, kind(r, show_invoices=show_invoices) or TaskKind.TASK) for r in page_rows],
        done={
            (r.instance_id, r.paperless_id): done[(r.instance_id, r.paperless_id)][1]
            for r in page_rows
            if (r.instance_id, r.paperless_id) in done_keys
        },
        total=len(rows),
        page=page,
        page_size=page_size,
        correspondents=_options(everything, "correspondent"),
        document_types=_options(everything, "document_type"),
    )


async def complete(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> bool:
    """Set the task field to false with the user's own token. Returns False if it already was.

    Raises ``ObjectNotFoundError`` for a document the user has not synced, and
    ``InvoiceEditError`` (not_configured or a Paperless-ngx error code) otherwise; the
    cache changes only after Paperless-ngx confirmed the change.
    """
    ctx = await editing.context(db, principal.user_id, instance_id, paperless_id, box)
    task_field = ctx.settings.task_field_id if ctx.settings is not None else None
    if task_field is None:
        raise InvoiceEditError("not_configured")
    connection_id = ctx.connection.id  # still known after a rollback
    try:
        return await _complete(db, principal, ctx, task_field, paperless_id, client)
    except InvoiceEditError as exc:
        # 0.7.0 (ADR-0021): the failed attempt is history; the status stays open.
        await db.rollback()
        await history.record(
            db,
            connection_id,
            paperless_id,
            history.Event.DONE,
            now=datetime.now(UTC),
            actor=principal.user_id,
            error=exc.reason,
        )
        await db.commit()
        raise


async def _complete(
    db: AsyncSession,
    principal: Principal,
    ctx: editing.Context,
    task_field: int,
    paperless_id: int,
    client: OutboundClient,
) -> bool:
    instance_id = ctx.instance.id
    fetched = await editing.fetch_current(client, ctx, paperless_id)
    current = fetched.item
    changed = editing.raw_fields(fetched.raw).get(task_field) is True
    if changed:
        # Every other field goes back exactly as Paperless-ngx sent it (PATCH replaces the list).
        body = {"custom_fields": editing.merged_fields(fetched.raw, {task_field: False})}
        try:
            path = f"documents/{paperless_id}/"
            answer = await send_json(client, ctx.instance.base_url, "PATCH", path, ctx.token, body)
        except PaperlessError as exc:
            raise InvoiceEditError(exc.code) from None
        item = parse_document(answer)
        if item is None:
            raise InvoiceEditError(OutboundErrorCode.INVALID_RESPONSE.value)
        current = item
    await db.execute(
        update(InvoiceDocument)
        .where(
            InvoiceDocument.connection_id == ctx.connection.id,
            InvoiceDocument.paperless_id == paperless_id,
        )
        .values(custom_fields=current["custom_fields"], modified=current["modified"])
    )
    # Done in DIGARTA, or already undone in Paperless-ngx: the record follows either way.
    if changed or await history.tracked(db, ctx.connection.id, paperless_id):
        await history.record(
            db,
            ctx.connection.id,
            paperless_id,
            history.Event.DONE if changed else history.Event.REMOVED,
            now=datetime.now(UTC),
            origin=history.Origin.DIGARTA if changed else history.Origin.PAPERLESS,
            actor=principal.user_id if changed else None,
            snapshot=history.Snapshot.of(current),
        )
    if changed:
        await record_event(
            db,
            action="task.complete",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="paperless_document",
            object_id=f"{instance_id}:{paperless_id}",
        )
    await db.commit()
    return changed


async def task_field(db: AsyncSession, instance_id: uuid.UUID) -> int | None:
    """The instance's task field (a boolean custom field), if an admin chose one."""
    return await db.scalar(
        select(InvoiceSettings.task_field_id).where(InvoiceSettings.instance_id == instance_id)
    )


SHOW_INVOICES_KEY = "tasks_show_invoices"


async def show_invoices(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """The user's stored choice; open invoices are shown unless the user turned them off."""
    user = await db.get_one(User, user_id)
    return (user.preferences or {}).get(SHOW_INVOICES_KEY) is not False


async def save_show_invoices(db: AsyncSession, user_id: uuid.UUID, value: bool) -> None:
    user = await db.get_one(User, user_id)
    user.preferences = {**(user.preferences or {}), SHOW_INVOICES_KEY: value}  # a new dict
    await db.commit()


async def done_rows(
    db: AsyncSession, user_id: uuid.UUID
) -> dict[tuple[uuid.UUID, int], tuple[InvoiceRow, datetime | None]]:
    """The user's done tasks from the task records (0.7.0, ADR-0021), as list rows."""
    from digarta.invoices.listing import _named, _names
    from digarta.invoices.models import TaskRecord
    from digarta.paperless.metadata import MetadataKind
    from digarta.paperless.models import PaperlessConnection, PaperlessInstance

    found = (
        await db.execute(
            select(TaskRecord, PaperlessConnection.id, PaperlessInstance)
            .join(PaperlessConnection, PaperlessConnection.id == TaskRecord.connection_id)
            .join(PaperlessInstance, PaperlessInstance.id == PaperlessConnection.instance_id)
            .where(PaperlessConnection.user_id == user_id, TaskRecord.status == "done")
        )
    ).all()
    names = await _names(db, {connection_id for _, connection_id, _ in found})
    result: dict[tuple[uuid.UUID, int], tuple[InvoiceRow, datetime | None]] = {}
    for task, connection_id, instance in found:
        lookup = names.get(connection_id, {})
        row = InvoiceRow(
            instance_id=instance.id,
            instance_name=instance.name,
            paperless_url=f"{instance.base_url.rstrip('/')}/documents/{task.paperless_id}/details",
            paperless_id=task.paperless_id,
            title=task.title or "",
            correspondent=_named(lookup, MetadataKind.CORRESPONDENT, task.correspondent_id),
            document_type=_named(lookup, MetadataKind.DOCUMENT_TYPE, task.document_type_id),
            created=task.created,
            paid=False,
            amount=None,
            payment_method=None,
            paid_on=None,
            invoice=False,
            task=True,
        )
        result[(instance.id, task.paperless_id)] = (row, task.done_at)
    return result
