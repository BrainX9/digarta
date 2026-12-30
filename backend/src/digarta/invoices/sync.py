"""Invoice cache per connection and its sync (FR-58, ADR-0013).

Every connection is synced with its own token, so a user only ever sees what Paperless-ngx
shows that user. Pages are built by DIGARTA (no ``next`` links), entries are validated, the
cache is replaced as a whole, and the number of entries is limited.
"""

import asyncio
import datetime as dt
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

import structlog
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.core.crypto import DecryptionError, SecretBox
from digarta.invoices.models import InvoiceDocument, InvoiceSettings, InvoiceSync
from digarta.jobs.enqueue import defer_in_transaction
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, PaperlessErrorCode, clean_text, get_json
from digarta.paperless.connections import TOKEN_UNREADABLE, decrypt_token
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata

log = structlog.get_logger(__name__)

Factory = async_sessionmaker[AsyncSession]
PAGE_SIZE: Final = 100
MAX_INVOICES: Final = 10_000
MAX_TITLE_LENGTH: Final = 255
MAX_VALUE_LENGTH: Final = 2000
SYNC_TIMEOUT_SECONDS: Final = 300
SYNC_LOCK: Final = "invoice_sync:{id}"
FIELDS: Final = "id,title,correspondent,document_type,created,modified,custom_fields"
ENCRYPTION_UNAVAILABLE: Final = "encryption_unavailable"
SYNC_FAILED: Final = "sync_failed"
_MAX_ID: Final = 2**63 - 1


@dataclass
class FetchResult:
    items: list[dict[str, object]] = field(default_factory=list)
    truncated: bool = False


def _id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= _MAX_ID:
        return None
    return value


def _value(value: object) -> tuple[bool, object]:
    """(usable, value) for a custom field value from Paperless-ngx."""
    if value is None or isinstance(value, bool):
        return True, value
    if isinstance(value, int | float):
        return True, value
    if isinstance(value, str):
        return len(value) <= MAX_VALUE_LENGTH, value
    if isinstance(value, list) and len(value) <= 100 and all(_id(v) for v in value):
        return True, value
    return False, None


def parse_document(raw: object) -> dict[str, object] | None:
    """A validated invoice document, or ``None`` if ``raw`` is not usable."""
    if not isinstance(raw, dict):
        return None
    paperless_id = _id(raw.get("id"))
    title = raw.get("title")
    if paperless_id is None or not isinstance(title, str):
        return None
    created: dt.date | None = None
    if isinstance(raw.get("created"), str):
        try:
            created = dt.date.fromisoformat(str(raw["created"])[:10])
        except ValueError:
            created = None
    modified: datetime | None = None
    if isinstance(raw.get("modified"), str):
        try:
            modified = datetime.fromisoformat(str(raw["modified"]))
        except ValueError:
            modified = None
    fields: list[dict[str, object]] = []
    raw_fields = raw.get("custom_fields")
    for entry in raw_fields if isinstance(raw_fields, list) else []:
        if not isinstance(entry, dict) or _id(entry.get("field")) is None:
            continue
        usable, value = _value(entry.get("value"))
        if usable:
            fields.append({"field": entry["field"], "value": value})
    return {
        "paperless_id": paperless_id,
        "title": clean_text(title, MAX_TITLE_LENGTH),
        "correspondent_id": _id(raw.get("correspondent")),
        "document_type_id": _id(raw.get("document_type")),
        "created": created,
        "modified": modified,
        "custom_fields": fields,
    }


def _open(settings: InvoiceSettings) -> list[object] | None:
    """The "open only" condition, if wanted: not paid, or the field is missing or empty."""
    if not settings.only_open or settings.paid_field_id is None:
        return None
    paid = settings.paid_field_id
    # Verified against 3.5.1 (ADR-0013).
    return ["OR", [[paid, "exact", False], [paid, "exists", False], [paid, "isnull", True]]]


def query(settings: InvoiceSettings) -> dict[str, str | int]:
    """Filter parameters: the invoice types and, if wanted, open invoices only."""
    params: dict[str, str | int] = {
        "document_type__id__in": ",".join(str(i) for i in sorted(settings.document_type_ids)),
        "fields": FIELDS,
        "page_size": PAGE_SIZE,
    }
    if (open_only := _open(settings)) is not None:
        params["custom_field_query"] = json.dumps(open_only)
    return params


def invoice_field_query(settings: InvoiceSettings) -> dict[str, str | int] | None:
    """Documents whose invoice field is yes (0.10.0, ADR-0025), of any type.

    Only ``true`` counts: no, an empty value and a missing field never make an invoice.
    """
    if settings.invoice_field_id is None:
        return None
    marked: list[object] = [settings.invoice_field_id, "exact", True]
    open_only = _open(settings)
    condition = marked if open_only is None else ["AND", [marked, open_only]]
    return {"custom_field_query": json.dumps(condition), "fields": FIELDS, "page_size": PAGE_SIZE}


def task_query(settings: InvoiceSettings) -> dict[str, str | int] | None:
    """Filter parameters for documents marked as tasks (0.6.0), of any document type."""
    if settings.task_field_id is None:
        return None
    return {
        "custom_field_query": json.dumps([settings.task_field_id, "exact", True]),
        "fields": FIELDS,
        "page_size": PAGE_SIZE,
    }


def queries(settings: InvoiceSettings, *, invoice_field: bool = True) -> list[dict[str, str | int]]:
    """Invoices by type, invoices by field (0.10.0) and tasks are fetched separately and kept
    once per document (ADR-0015, ADR-0025): a document found twice is one cache row.

    ``invoice_field`` False leaves out the field query (the field is unknown to the user's
    connection, see ``sync``), so the other queries still work.
    """
    result = [query(settings)] if settings.document_type_ids else []
    marked = invoice_field_query(settings) if invoice_field else None
    tasks = task_query(settings)
    return result + ([marked] if marked else []) + ([tasks] if tasks else [])


def is_configured(settings: InvoiceSettings | None) -> bool:
    return settings is not None and bool(
        settings.document_type_ids or settings.task_field_id or settings.invoice_field_id
    )


async def fetch(
    client: OutboundClient,
    base_url: str,
    token: str,
    settings: InvoiceSettings,
    *,
    invoice_field: bool = True,
) -> FetchResult:
    result = FetchResult()
    seen: set[int] = set()
    for params in queries(settings, invoice_field=invoice_field):
        if await _fetch_query(client, base_url, token, params, result, seen):
            break
    return result


async def _fetch_query(
    client: OutboundClient,
    base_url: str,
    token: str,
    params: dict[str, str | int],
    result: FetchResult,
    seen: set[int],
) -> bool:
    """Adds the documents of one query; True when the limit was reached."""
    received = 0
    page = 1
    while True:
        body, _ = await get_json(client, base_url, "documents/", token, {**params, "page": page})
        if not isinstance(body, dict):
            raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
        count, results = body.get("count"), body.get("results")
        if isinstance(count, bool) or not isinstance(count, int) or not isinstance(results, list):
            raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
        new_ids = 0
        for raw in results:
            item = parse_document(raw)
            if item is None:
                continue
            paperless_id = int(str(item["paperless_id"]))
            if paperless_id in seen:
                continue  # an invoice that is a task too, or a repeated page
            new_ids += 1
            if len(result.items) >= MAX_INVOICES:
                result.truncated = True
                return True
            seen.add(paperless_id)
            result.items.append(item)
        received += len(results)
        if not results or received >= count:
            return False
        if page > 1 and new_ids == 0:
            raise PaperlessError(PaperlessErrorCode.PAGINATION_IGNORED)
        page += 1


def _now() -> datetime:
    return datetime.now(UTC)


async def sync(
    factory: Factory, connection_id: uuid.UUID, *, box: SecretBox | None, client: OutboundClient
) -> None:
    """Replace the connection's invoice cache; on failure the old cache stays."""
    async with factory() as db:
        row = (
            await db.execute(
                select(PaperlessConnection, PaperlessInstance.base_url, InvoiceSettings)
                .join(PaperlessInstance, PaperlessInstance.id == PaperlessConnection.instance_id)
                .outerjoin(
                    InvoiceSettings,
                    InvoiceSettings.instance_id == PaperlessConnection.instance_id,
                )
                .where(PaperlessConnection.id == connection_id)
            )
        ).one_or_none()
    if row is None:
        return
    connection, base_url, settings = row
    invoice_field = settings is not None and await _knows_invoice_field(
        factory, connection_id, settings
    )
    error: str | None = None
    result = FetchResult()
    if settings is not None and is_configured(settings):
        token: str | None = None
        if box is None:
            error = ENCRYPTION_UNAVAILABLE
        else:
            try:
                token = decrypt_token(box, connection)
            except DecryptionError:
                error = TOKEN_UNREADABLE
        if token is not None:
            try:
                async with asyncio.timeout(SYNC_TIMEOUT_SECONDS):
                    result = await fetch(
                        client, base_url, token, settings, invoice_field=invoice_field
                    )
            except PaperlessError as exc:
                error = exc.code
            except Exception as exc:  # never leave the sync pending forever
                await log.aerror(
                    "invoice sync failed",
                    connection_id=str(connection_id),
                    error_type=type(exc).__name__,
                )
                error = SYNC_FAILED
    async with factory() as db:
        if await db.get(PaperlessConnection, connection_id) is None:
            return  # removed meanwhile
        if error is None:
            await db.execute(
                delete(InvoiceDocument).where(InvoiceDocument.connection_id == connection_id)
            )
            db.add_all(InvoiceDocument(connection_id=connection_id, **i) for i in result.items)
        state = await db.get(InvoiceSync, connection_id) or InvoiceSync(connection_id=connection_id)
        state.error_code = error
        if error is None:
            state.synced_at = _now()
            state.truncated = result.truncated
            if not result.truncated and settings is not None:
                # 0.7.0 (ADR-0021): only a complete picture may close tasks.
                from digarta.invoices import history  # history is independent of the sync

                await history.reconcile(
                    db, connection_id, result.items, settings.task_field_id, now=state.synced_at
                )
        db.add(state)
        await db.commit()
    await log.ainfo(
        "invoices synced" if error is None else "invoices not synced",
        connection_id=str(connection_id),
        count=len(result.items),
        error_code=error,
    )


async def _knows_invoice_field(
    factory: Factory, connection_id: uuid.UUID, settings: InvoiceSettings
) -> bool:
    """Whether the connection's metadata cache has the invoice field as a yes/no field.

    Paperless-ngx refuses a query with an unknown field (deleted, or not visible to this
    user's token), which would stop the whole sync. Without it, invoices are found by type
    only and a warning is logged; admins see the problem in the invoice settings.
    """
    if settings.invoice_field_id is None:
        return False
    async with factory() as db:
        details = await db.scalar(
            select(PaperlessMetadata.details).where(
                PaperlessMetadata.connection_id == connection_id,
                PaperlessMetadata.kind == MetadataKind.CUSTOM_FIELD.value,
                PaperlessMetadata.paperless_id == settings.invoice_field_id,
            )
        )
    usable = isinstance(details, dict) and details.get("data_type") == "boolean"
    if not usable:
        await log.awarning(
            "invoice field not usable, invoices found by type only",
            connection_id=str(connection_id),
            field_id=settings.invoice_field_id,
            reason="wrong_type" if details is not None else "missing",
        )
    return usable


async def request_sync(db: AsyncSession, connection_id: uuid.UUID, *, now: datetime) -> None:
    """Mark and enqueue a sync in the caller's transaction; a waiting one is not duplicated."""
    from digarta.invoices.tasks import sync_invoices  # tasks import this module

    await db.execute(
        insert(InvoiceSync)
        .values(connection_id=connection_id, requested_at=now, truncated=False)
        .on_conflict_do_update(
            index_elements=[InvoiceSync.connection_id], set_={"requested_at": now}
        )
    )
    lock = SYNC_LOCK.format(id=connection_id)
    try:
        async with db.begin_nested():
            await defer_in_transaction(
                db, sync_invoices, queueing_lock=lock, lock=lock, connection_id=str(connection_id)
            )
    except AlreadyEnqueued:
        pass


async def configured_connections(
    db: AsyncSession, user_id: uuid.UUID | None = None
) -> Sequence[PaperlessConnection]:
    """Connections whose instance has invoice types, an invoice or a task field (optionally of
    one user)."""
    query_ = (
        select(PaperlessConnection)
        .join(InvoiceSettings, InvoiceSettings.instance_id == PaperlessConnection.instance_id)
        .where(
            or_(
                InvoiceSettings.document_type_ids != [],
                InvoiceSettings.task_field_id.is_not(None),
                InvoiceSettings.invoice_field_id.is_not(None),
            )
        )
    )
    if user_id is not None:
        query_ = query_.where(PaperlessConnection.user_id == user_id)
    return list(await db.scalars(query_))


async def request_user_sync(db: AsyncSession, user_id: uuid.UUID, *, now: datetime) -> int:
    connections = await configured_connections(db, user_id)
    for connection in connections:
        await request_sync(db, connection.id, now=now)
    await db.commit()
    return len(connections)


async def request_stale_syncs(factory: Factory, *, now: datetime, max_age: timedelta) -> int:
    async with factory() as db:
        stale = [
            c.id
            for c in await configured_connections(db)
            if not await db.scalar(
                select(InvoiceSync.connection_id).where(
                    InvoiceSync.connection_id == c.id,
                    or_(
                        InvoiceSync.synced_at > now - max_age,
                        InvoiceSync.requested_at > now - max_age,
                    ),
                )
            )
        ]
        for connection_id in stale:
            await request_sync(db, connection_id, now=now)
        await db.commit()
    return len(stale)
