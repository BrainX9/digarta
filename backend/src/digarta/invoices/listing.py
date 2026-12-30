"""The invoice list of a user over all own connections (FR-58, ADR-0013; 0.3.0 paging and sums).

The user's cached invoices are read in one query and filtered, summed, sorted and paged here:
the configured custom field IDs differ per instance, and the cache is bounded per connection
(``sync.MAX_INVOICES``). Only one page goes to the browser. Sums use ``Decimal``, per currency.
"""

import datetime as dt
import math
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.invoices.models import InvoiceDocument, InvoiceSettings, InvoiceSync
from digarta.invoices.sync import configured_connections
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata

PAGE_SIZES: Final = (25, 50, 100)
DEFAULT_CURRENCY: Final = "EUR"
_MONEY: Final = re.compile(r"^([A-Z]{3})?(-?\d{1,12}(?:\.\d{1,2})?)$")
_DATE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PaidFilter(StrEnum):
    ALL = "all"
    OPEN = "open"
    PAID = "paid"


class DueFilter(StrEnum):
    ALL = "all"
    OVERDUE = "overdue"
    TODAY = "today"
    UPCOMING = "upcoming"
    NONE = "none"


class DueState(StrEnum):
    NONE = "none"
    UPCOMING = "upcoming"
    TODAY = "today"
    OVERDUE = "overdue"
    PAID = "paid"


class SortOrder(StrEnum):
    CREATED = "created"  # newest first
    DUE = "due"  # earliest due date first, without one last


@dataclass(frozen=True)
class Named:
    id: int
    name: str


@dataclass(frozen=True)
class InvoiceRow:
    instance_id: uuid.UUID
    instance_name: str
    paperless_url: str
    paperless_id: int
    title: str
    correspondent: Named | None
    document_type: Named | None
    created: dt.date | None
    paid: bool
    amount: str | None
    payment_method: str | None
    paid_on: str | None
    due_on: dt.date | None = None
    due_state: DueState = DueState.NONE
    currency: str = DEFAULT_CURRENCY
    # 0.6.0 (ADR-0015): the cache holds invoices and tasks, each document once.
    invoice: bool = True  # matches the invoice rules (type and, if set, "open only")
    task: bool = False  # the task field is true


@dataclass(frozen=True)
class Total:
    currency: str
    amount: Decimal
    count: int


@dataclass
class InvoicePage:
    items: list[InvoiceRow]
    total: int
    page: int
    page_size: int
    open_totals: list[Total] = field(default_factory=list)
    open_without_amount: int = 0
    correspondents: list[Named] = field(default_factory=list)
    document_types: list[Named] = field(default_factory=list)


@dataclass(frozen=True)
class SyncRow:
    instance_id: uuid.UUID
    instance_name: str
    synced_at: dt.datetime | None
    requested_at: dt.datetime | None
    error_code: str | None
    truncated: bool


def _value(fields: list[dict[str, object]], field_id: int | None) -> object:
    if field_id is None:
        return None
    return next((f.get("value") for f in fields if f.get("field") == field_id), None)


def money(value: str | None, default_currency: str) -> tuple[str, Decimal] | None:
    """``("EUR", Decimal("12.50"))`` for a Paperless-ngx monetary value; no currency = default."""
    match = _MONEY.fullmatch(value) if value else None
    if match is None:
        return None
    return match[1] or default_currency, Decimal(match[2])


def due_date(value: object) -> dt.date | None:
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def due_state(paid: bool, due_on: dt.date | None, today: dt.date) -> DueState:
    if paid:
        return DueState.PAID
    if due_on is None:
        return DueState.NONE
    if due_on < today:
        return DueState.OVERDUE
    return DueState.TODAY if due_on == today else DueState.UPCOMING


def _due_matches(row: InvoiceRow, due: DueFilter) -> bool:
    if due is DueFilter.ALL:
        return True
    if due is DueFilter.NONE:
        return row.due_on is None
    return row.due_state.value == due.value


def _sort_key_created(row: InvoiceRow) -> tuple[object, ...]:
    created = row.created.toordinal() if row.created else 0
    return (
        row.created is None,
        -created,
        row.instance_name.lower(),
        str(row.instance_id),
        -row.paperless_id,
    )


def _sort_key_due(row: InvoiceRow) -> tuple[object, ...]:
    due = row.due_on.toordinal() if row.due_on else 0
    return (row.due_on is None, due, *_sort_key_created(row))


def _totals(rows: list[InvoiceRow]) -> tuple[list[Total], int]:
    sums: dict[str, tuple[Decimal, int]] = {}
    without = 0
    for row in rows:
        if row.paid:
            continue
        parsed = money(row.amount, row.currency)
        if parsed is None:
            without += 1
            continue
        currency, amount = parsed
        total, count = sums.get(currency, (Decimal(0), 0))
        sums[currency] = (total + amount, count + 1)
    return [Total(c, a, n) for c, (a, n) in sorted(sums.items())], without


def _options(rows: list[InvoiceRow], key: str) -> list[Named]:
    seen: dict[int, str] = {}
    for row in rows:
        value: Named | None = getattr(row, key)
        if value is not None:
            seen.setdefault(value.id, value.name)
    return [Named(i, n) for i, n in sorted(seen.items(), key=lambda e: (e[1].lower(), e[0]))]


def _filter(
    rows: list[InvoiceRow],
    *,
    correspondent_id: int | None,
    document_type_id: int | None,
    instance_id: uuid.UUID | None,
    paid: PaidFilter,
    due: DueFilter,
) -> list[InvoiceRow]:
    return [
        r
        for r in rows
        if (instance_id is None or r.instance_id == instance_id)
        and (
            correspondent_id is None or (r.correspondent and r.correspondent.id == correspondent_id)
        )
        and (
            document_type_id is None or (r.document_type and r.document_type.id == document_type_id)
        )
        and (paid is PaidFilter.ALL or r.paid == (paid is PaidFilter.PAID))
        and _due_matches(r, due)
    ]


async def filtered_rows(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    correspondent_id: int | None = None,
    document_type_id: int | None = None,
    instance_id: uuid.UUID | None = None,
    paid: PaidFilter = PaidFilter.ALL,
    due: DueFilter = DueFilter.ALL,
    today: dt.date | None = None,
) -> list[InvoiceRow]:
    """Every invoice of the user matching the filters (for bulk changes), in list order."""
    rows = _filter(
        await invoice_rows(db, user_id, today or dt.datetime.now(dt.UTC).date()),
        correspondent_id=correspondent_id,
        document_type_id=document_type_id,
        instance_id=instance_id,
        paid=paid,
        due=due,
    )
    return sorted(rows, key=_sort_key_created)


async def list_invoices(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    correspondent_id: int | None = None,
    document_type_id: int | None = None,
    instance_id: uuid.UUID | None = None,
    paid: PaidFilter = PaidFilter.ALL,
    due: DueFilter = DueFilter.ALL,
    sort: SortOrder = SortOrder.CREATED,
    page: int = 1,
    page_size: int = PAGE_SIZES[0],
    today: dt.date | None = None,
) -> InvoicePage:
    """One page of the user's invoices; sums and counts cover every filtered invoice."""
    today = today or dt.datetime.now(dt.UTC).date()
    everything = await invoice_rows(db, user_id, today)
    rows = _filter(
        everything,
        correspondent_id=correspondent_id,
        document_type_id=document_type_id,
        instance_id=instance_id,
        paid=paid,
        due=due,
    )
    rows.sort(key=_sort_key_due if sort is SortOrder.DUE else _sort_key_created)
    pages = max(1, math.ceil(len(rows) / page_size))
    page = min(max(page, 1), pages)  # past the end: the last page
    totals, without = _totals(rows)
    return InvoicePage(
        items=rows[(page - 1) * page_size : page * page_size],
        total=len(rows),
        page=page,
        page_size=page_size,
        open_totals=totals,
        open_without_amount=without,
        correspondents=_options(everything, "correspondent"),
        document_types=_options(everything, "document_type"),
    )


def is_invoice(
    settings: InvoiceSettings, document_type_id: int | None, fields: list[dict[str, object]]
) -> bool:
    """An invoice by its type OR by its invoice field set to yes (0.10.0, ADR-0025).

    No, an empty value, a missing field or no field configured never count as yes.
    """
    if document_type_id is not None and document_type_id in settings.document_type_ids:
        return True
    return settings.invoice_field_id is not None and (
        _value(fields, settings.invoice_field_id) is True
    )


async def invoice_rows(db: AsyncSession, user_id: uuid.UUID, today: dt.date) -> list[InvoiceRow]:
    """The rows of the invoice list: exactly what the invoice rules fetch (unchanged in 0.6.0)."""
    return [r for r in await all_rows(db, user_id, today) if r.invoice]


async def all_rows(db: AsyncSession, user_id: uuid.UUID, today: dt.date) -> list[InvoiceRow]:
    """Every cached document of the user, invoices and tasks."""
    query = (
        select(InvoiceDocument, PaperlessConnection, PaperlessInstance, InvoiceSettings)
        .join(PaperlessConnection, PaperlessConnection.id == InvoiceDocument.connection_id)
        .join(PaperlessInstance, PaperlessInstance.id == PaperlessConnection.instance_id)
        .join(InvoiceSettings, InvoiceSettings.instance_id == PaperlessInstance.id)
        .where(PaperlessConnection.user_id == user_id)
    )
    found = (await db.execute(query)).all()
    names = await _names(db, {connection.id for _, connection, _, _ in found})
    result: list[InvoiceRow] = []
    for document, connection, instance, settings in found:
        fields = document.custom_fields
        is_paid = _value(fields, settings.paid_field_id) is True
        lookup = names.get(connection.id, {})
        method = _value(fields, settings.payment_method_field_id)
        options = lookup.get((MetadataKind.CUSTOM_FIELD, settings.payment_method_field_id))
        amount_field = lookup.get((MetadataKind.CUSTOM_FIELD, settings.amount_field_id))
        currency = amount_field[1].get("default_currency") if amount_field else None
        amount, paid_on = (
            _value(fields, settings.amount_field_id),
            _value(fields, settings.paid_on_field_id),
        )
        due_on = due_date(_value(fields, settings.due_on_field_id))
        invoice = is_invoice(settings, document.document_type_id, fields) and not (
            settings.only_open and settings.paid_field_id is not None and is_paid
        )
        result.append(
            InvoiceRow(
                instance_id=instance.id,
                instance_name=instance.name,
                paperless_url=f"{instance.base_url.rstrip('/')}/documents/{document.paperless_id}/details",
                paperless_id=document.paperless_id,
                title=document.title,
                correspondent=_named(lookup, MetadataKind.CORRESPONDENT, document.correspondent_id),
                document_type=_named(lookup, MetadataKind.DOCUMENT_TYPE, document.document_type_id),
                created=document.created,
                paid=is_paid,
                amount=amount if isinstance(amount, str) else None,
                payment_method=_option(options, method),
                paid_on=paid_on if isinstance(paid_on, str) else None,
                due_on=due_on,
                due_state=due_state(is_paid, due_on, today),
                currency=currency if isinstance(currency, str) else DEFAULT_CURRENCY,
                invoice=invoice,
                task=settings.task_field_id is not None
                and _value(fields, settings.task_field_id) is True,
            )
        )
    return result


Lookup = dict[tuple[MetadataKind, int | None], tuple[str, dict[str, object]]]


async def _names(db: AsyncSession, connection_ids: set[uuid.UUID]) -> dict[uuid.UUID, Lookup]:
    result: dict[uuid.UUID, Lookup] = {c: {} for c in connection_ids}
    if connection_ids:
        for item in await db.scalars(
            select(PaperlessMetadata).where(PaperlessMetadata.connection_id.in_(connection_ids))
        ):
            result[item.connection_id][(MetadataKind(item.kind), item.paperless_id)] = (
                item.name,
                item.details,
            )
    return result


def _named(lookup: Lookup, kind: MetadataKind, paperless_id: int | None) -> Named | None:
    if paperless_id is None:
        return None
    entry = lookup.get((kind, paperless_id))
    return Named(paperless_id, entry[0] if entry else f"#{paperless_id}")


def _option(field: tuple[str, dict[str, object]] | None, value: object) -> str | None:
    if not isinstance(value, str):
        return None
    options = field[1].get("select_options") if field else None
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict) and option.get("id") == value:
            return str(option.get("label"))
    return value


async def sync_states(db: AsyncSession, user_id: uuid.UUID) -> Sequence[SyncRow]:
    rows: list[SyncRow] = []
    for connection in await configured_connections(db, user_id):
        instance = await db.get_one(PaperlessInstance, connection.instance_id)
        state = await db.get(InvoiceSync, connection.id)
        rows.append(
            SyncRow(
                instance_id=instance.id,
                instance_name=instance.name,
                synced_at=state.synced_at if state else None,
                requested_at=state.requested_at if state else None,
                error_code=state.error_code if state else None,
                truncated=state.truncated if state else False,
            )
        )
    return sorted(rows, key=lambda r: r.instance_name.lower())
