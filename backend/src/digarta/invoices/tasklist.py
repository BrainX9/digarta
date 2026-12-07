"""The task list (0.6.0, ADR-0015): documents that still need an action.

A row is shown if its task field is true, or, when the user wants it, if it is an open invoice.
Both come from the same per-connection cache, so a document that is both appears once.
Completing a task sets only the task field to false in Paperless-ngx; nothing else changes.
"""

import datetime as dt
import math
import uuid
from dataclasses import dataclass, field
from enum import StrEnum

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.principal import Principal
from digarta.core.crypto import SecretBox
from digarta.invoices import editing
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


@dataclass
class TaskPage:
    items: list[tuple[InvoiceRow, TaskKind]]
    total: int
    page: int
    page_size: int
    correspondents: list[Named] = field(default_factory=list)
    document_types: list[Named] = field(default_factory=list)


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
) -> TaskPage:
    everything = [
        r
        for r in await all_rows(db, user_id, today or dt.datetime.now(dt.UTC).date())
        if kind(r, show_invoices=show_invoices) is not None
    ]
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
    return TaskPage(
        items=[
            (r, kind(r, show_invoices=show_invoices) or TaskKind.TASK)
            for r in rows[(page - 1) * page_size : page * page_size]
        ],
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
    task_field = ctx.settings.task_field_id
    if task_field is None:
        raise InvoiceEditError("not_configured")
    current, _ = await editing.fetch(client, ctx, paperless_id)
    values: dict[int, object] = {}
    existing = current["custom_fields"]
    for entry in existing if isinstance(existing, list) else []:
        values[int(str(entry["field"]))] = entry["value"]
    changed = values.get(task_field) is True
    if changed:
        # Every other field is sent back unchanged (PATCH replaces the list).
        values[task_field] = False
        body = {"custom_fields": [{"field": k, "value": v} for k, v in sorted(values.items())]}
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
