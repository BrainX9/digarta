"""The invoice list of a user over all own connections (FR-58, ADR-0013)."""

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.invoices.models import InvoiceDocument, InvoiceSettings, InvoiceSync
from digarta.invoices.sync import configured_connections
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata


class PaidFilter(StrEnum):
    ALL = "all"
    OPEN = "open"
    PAID = "paid"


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


async def list_invoices(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    correspondent_id: int | None = None,
    document_type_id: int | None = None,
    instance_id: uuid.UUID | None = None,
    paid: PaidFilter = PaidFilter.ALL,
) -> list[InvoiceRow]:
    query = (
        select(InvoiceDocument, PaperlessConnection, PaperlessInstance, InvoiceSettings)
        .join(PaperlessConnection, PaperlessConnection.id == InvoiceDocument.connection_id)
        .join(PaperlessInstance, PaperlessInstance.id == PaperlessConnection.instance_id)
        .join(InvoiceSettings, InvoiceSettings.instance_id == PaperlessInstance.id)
        .where(PaperlessConnection.user_id == user_id)
        .order_by(InvoiceDocument.created.desc().nulls_last(), InvoiceDocument.paperless_id.desc())
    )
    if correspondent_id is not None:
        query = query.where(InvoiceDocument.correspondent_id == correspondent_id)
    if document_type_id is not None:
        query = query.where(InvoiceDocument.document_type_id == document_type_id)
    if instance_id is not None:
        query = query.where(PaperlessInstance.id == instance_id)
    rows = (await db.execute(query)).all()
    names = await _names(db, {connection.id for _, connection, _, _ in rows})
    result: list[InvoiceRow] = []
    for document, connection, instance, settings in rows:
        fields = document.custom_fields
        is_paid = _value(fields, settings.paid_field_id) is True
        if (paid is PaidFilter.OPEN and is_paid) or (paid is PaidFilter.PAID and not is_paid):
            continue
        lookup = names.get(connection.id, {})
        method = _value(fields, settings.payment_method_field_id)
        options = lookup.get((MetadataKind.CUSTOM_FIELD, settings.payment_method_field_id))
        amount, paid_on = (
            _value(fields, settings.amount_field_id),
            _value(fields, settings.paid_on_field_id),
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
