"""Bulk change of the paid status of invoices (0.4.0, ADR-0013).

Selection: explicit invoices, or "all filtered" minus exclusions. Both are resolved against the
user's own invoice cache only, so an invoice of someone else (or one that was just typed in) is
never part of it. The user confirms a count; if the resolved list has a different size, nothing
happens (``selection_changed``), so invoices that appeared meanwhile are never changed. The
confirmed list is frozen as ``InvoiceBulkItem`` rows and processed by a worker job.

Per invoice the job checks access again (own connection, invoice still in the own cache),
reads the document from Paperless-ngx and writes back all custom fields with only "Paid"
changed (PATCH replaces the list). "Paid on" and every other field stay as they are (decided by
the PO). An invoice already in the target state counts as ``unchanged``; this also makes a
repeated run, or a retry after a timeout whose write did succeed, harmless.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.invoices import editing
from digarta.invoices.listing import InvoiceRow
from digarta.invoices.models import InvoiceBulkItem, InvoiceBulkOperation, InvoiceDocument
from digarta.invoices.sync import parse_document
from digarta.jobs.enqueue import defer_in_transaction
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, send_json

log = structlog.get_logger(__name__)

MAX_ITEMS: Final = 1000
LOCK: Final = "invoice-bulk-{id}"

Key = tuple[uuid.UUID, int]


class BulkAction(StrEnum):
    PAID = "paid"
    OPEN = "open"


class ItemOutcome(StrEnum):
    PENDING = "pending"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    FAILED = "failed"


class BulkError(Exception):
    """``reason``: empty, too_many, selection_changed (with ``count``), operation_running,
    not_finished, nothing_to_retry."""

    def __init__(self, reason: str, count: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.count = count


@dataclass(frozen=True)
class FailedItem:
    instance_id: uuid.UUID
    paperless_id: int
    title: str
    error_code: str


@dataclass
class OperationView:
    operation: InvoiceBulkOperation
    counts: dict[ItemOutcome, int]
    failed: list[FailedItem] = field(default_factory=list)

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def select_rows(rows: list[InvoiceRow], exclude: set[Key]) -> list[InvoiceRow]:
    """``rows`` without the excluded invoices and without duplicates, in their order."""
    seen: set[Key] = set()
    result: list[InvoiceRow] = []
    for row in rows:
        key = (row.instance_id, row.paperless_id)
        if key in exclude or key in seen:
            continue
        seen.add(key)
        result.append(row)
    return result


async def start(
    db: AsyncSession,
    user_id: uuid.UUID,
    action: BulkAction,
    rows: list[InvoiceRow],
    *,
    expected_count: int | None,
    now: datetime,
) -> uuid.UUID:
    """Freeze ``rows`` as a new operation and enqueue it (one running operation per user)."""
    if not rows:
        raise BulkError("empty")
    if len(rows) > MAX_ITEMS:
        raise BulkError("too_many", len(rows))
    if expected_count is not None and expected_count != len(rows):
        raise BulkError("selection_changed", len(rows))
    running = await db.scalar(
        select(InvoiceBulkOperation.id).where(
            InvoiceBulkOperation.user_id == user_id, InvoiceBulkOperation.finished_at.is_(None)
        )
    )
    if running is not None:
        raise BulkError("operation_running")
    from digarta.invoices.tasks import run_bulk_operation  # tasks import this module

    operation = InvoiceBulkOperation(
        id=uuid.uuid7(), user_id=user_id, action=action.value, created_at=now
    )
    db.add(operation)
    await db.flush()
    db.add_all(
        InvoiceBulkItem(
            operation_id=operation.id,
            instance_id=row.instance_id,
            paperless_id=row.paperless_id,
            title=row.title,
            outcome=ItemOutcome.PENDING.value,
        )
        for row in rows
    )
    lock = LOCK.format(id=operation.id)
    await defer_in_transaction(
        db, run_bulk_operation, queueing_lock=lock, lock=lock, operation_id=str(operation.id)
    )
    await db.commit()
    return operation.id


async def view(db: AsyncSession, user_id: uuid.UUID, operation_id: uuid.UUID) -> OperationView:
    operation = await db.get(InvoiceBulkOperation, operation_id)
    if operation is None or operation.user_id != user_id:
        raise ObjectNotFoundError
    counts = {o: 0 for o in ItemOutcome}
    for outcome, count in await db.execute(
        select(InvoiceBulkItem.outcome, func.count())
        .where(InvoiceBulkItem.operation_id == operation_id)
        .group_by(InvoiceBulkItem.outcome)
    ):
        counts[ItemOutcome(outcome)] = count
    failed = [
        FailedItem(i.instance_id, i.paperless_id, i.title, i.error_code or "error")
        for i in await db.scalars(
            select(InvoiceBulkItem)
            .where(
                InvoiceBulkItem.operation_id == operation_id,
                InvoiceBulkItem.outcome == ItemOutcome.FAILED.value,
            )
            .order_by(InvoiceBulkItem.title, InvoiceBulkItem.paperless_id)
        )
    ]
    return OperationView(operation, counts, failed)


async def failed_keys(db: AsyncSession, user_id: uuid.UUID, operation_id: uuid.UUID) -> set[Key]:
    """The failed invoices of a finished operation of the user (for a retry)."""
    current = await view(db, user_id, operation_id)
    if current.operation.finished_at is None:
        raise BulkError("not_finished")
    if not current.failed:
        raise BulkError("nothing_to_retry")
    return {(f.instance_id, f.paperless_id) for f in current.failed}


async def _apply(
    db: AsyncSession,
    user_id: uuid.UUID,
    item: InvoiceBulkItem,
    target: bool,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> tuple[ItemOutcome, str | None]:
    """Change one invoice; access is checked again right before."""
    try:
        ctx = await editing.context(db, user_id, item.instance_id, item.paperless_id, box)
    except ObjectNotFoundError:
        return ItemOutcome.FAILED, "not_available"
    except editing.InvoiceEditError as exc:
        return ItemOutcome.FAILED, exc.reason
    paid_field = ctx.settings.paid_field_id
    if paid_field is None:
        return ItemOutcome.FAILED, "field_missing"
    try:
        current, _ = await editing.fetch(client, ctx, item.paperless_id)
    except editing.InvoiceEditError as exc:
        return ItemOutcome.FAILED, exc.reason
    values: dict[int, object] = {}
    existing = current["custom_fields"]
    for entry in existing if isinstance(existing, list) else []:
        values[int(str(entry["field"]))] = entry["value"]
    if (values.get(paid_field) is True) == target:
        updated = current
        outcome = ItemOutcome.UNCHANGED
    else:
        values[paid_field] = target
        body = {"custom_fields": [{"field": k, "value": v} for k, v in sorted(values.items())]}
        try:
            answer = await send_json(
                client,
                ctx.instance.base_url,
                "PATCH",
                f"documents/{item.paperless_id}/",
                ctx.token,
                body,
            )
        except PaperlessError as exc:
            return ItemOutcome.FAILED, exc.code
        parsed = parse_document(answer)
        if parsed is None:
            return ItemOutcome.FAILED, OutboundErrorCode.INVALID_RESPONSE.value
        updated, outcome = parsed, ItemOutcome.UPDATED
    await db.execute(  # the list shows the new state right away
        update(InvoiceDocument)
        .where(
            InvoiceDocument.connection_id == ctx.connection.id,
            InvoiceDocument.paperless_id == item.paperless_id,
        )
        .values(custom_fields=updated["custom_fields"], modified=updated["modified"])
    )
    return outcome, None


async def run(
    factory: async_sessionmaker[AsyncSession],
    operation_id: uuid.UUID,
    *,
    box: SecretBox | None,
    client: OutboundClient,
    now: datetime,
) -> None:
    """Process the pending items one by one (also after a restart) and finish the operation."""
    async with factory() as db:
        operation = await db.get(InvoiceBulkOperation, operation_id)
        if operation is None or operation.finished_at is not None:
            return
        user_id, target = operation.user_id, operation.action == BulkAction.PAID.value
        pending = list(
            await db.scalars(
                select(InvoiceBulkItem).where(
                    InvoiceBulkItem.operation_id == operation_id,
                    InvoiceBulkItem.outcome == ItemOutcome.PENDING.value,
                )
            )
        )
    for item in pending:
        async with factory() as db:
            outcome, error = await _apply(db, user_id, item, target, box=box, client=client)
            await db.execute(
                update(InvoiceBulkItem)
                .where(
                    InvoiceBulkItem.operation_id == operation_id,
                    InvoiceBulkItem.instance_id == item.instance_id,
                    InvoiceBulkItem.paperless_id == item.paperless_id,
                )
                .values(outcome=outcome.value, error_code=error)
            )
            await db.commit()
    async with factory() as db:
        result = await view(db, user_id, operation_id)
        result.operation.finished_at = now
        details: dict[str, object] = {
            "target": result.operation.action,
            **{o.value: n for o, n in result.counts.items() if o is not ItemOutcome.PENDING},
        }
        await record_event(
            db,
            action="invoice.bulk_update",
            outcome=Outcome.FAILURE if result.counts[ItemOutcome.FAILED] else Outcome.SUCCESS,
            actor_user_id=user_id,
            object_type="invoice_bulk_operation",
            object_id=str(operation_id),
            details=details,
        )
        await db.commit()
    await log.ainfo("invoice bulk operation finished", operation_id=str(operation_id), **details)
