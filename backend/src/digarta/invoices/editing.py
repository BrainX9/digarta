"""Editing an invoice and writing it back to Paperless-ngx (FR-59, ADR-0013).

Only documents in the user's own invoice cache can be edited, always through the user's own
connection. Values are validated like the review form (#28). Before writing, the document is
loaded again: if ``modified`` differs from the value the edit started from, nothing is written
(conflict). Paperless-ngx replaces the whole ``custom_fields`` list on PATCH, so DIGARTA sends
every field of the document, exactly as Paperless-ngx returned it.

0.6.5 (ADR-0017): ``save_document`` is the one way to change a Paperless-ngx document from
DIGARTA (invoice editor, task detail view, done/reopen). Only fields that differ from the current
state are sent; custom fields the user did not touch go back unchanged.
"""

import datetime as dt
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final

from sqlalchemy import exists, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.documents.metadata import CustomFieldValue, FieldError, RevisionContent, validate
from digarta.documents.models import DocumentExport, ExportStatus
from digarta.documents.revisions import RevisionError, known_metadata
from digarta.ingestion.models import Document
from digarta.invoices.models import InvoiceDocument, InvoiceSettings
from digarta.invoices.sync import parse_document
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, get_json, send_json
from digarta.paperless.connections import TOKEN_UNREADABLE, decrypt_token
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata

FIELDS = "id,title,correspondent,document_type,created,modified,custom_fields"
# Everything the task detail view shows (0.6.5).
DOCUMENT_FIELDS: Final = f"{FIELDS},tags,archive_serial_number,owner,added"
# Top-level fields DIGARTA may change; nothing else is ever sent (no mass assignment).
EDITABLE: Final = (
    "title",
    "created",
    "correspondent",
    "document_type",
    "tags",
    "archive_serial_number",
)


class InvoiceEditError(Exception):
    """``reason``: conflict, invalid_metadata (with ``errors``), not_connected,
    metadata_unavailable, encryption_unavailable, token_unreadable, or a Paperless-ngx code."""

    def __init__(self, reason: str, errors: list[FieldError] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.errors = errors or []


@dataclass
class InvoiceDetail:
    instance: PaperlessInstance
    settings: InvoiceSettings
    paperless_id: int
    title: str
    modified: str
    correspondent: int | None
    custom_fields: list[dict[str, object]]
    definitions: list[PaperlessMetadata] = field(default_factory=list)
    correspondents: list[PaperlessMetadata] = field(default_factory=list)


@dataclass(frozen=True)
class Context:
    connection: PaperlessConnection
    instance: PaperlessInstance
    settings: InvoiceSettings | None  # None: no invoice/task settings for the instance
    token: str


async def _exported_by(
    db: AsyncSession, user_id: uuid.UUID, instance_id: uuid.UUID, paperless_id: int
) -> bool:
    """Whether the user transferred this very document to this instance with DIGARTA."""
    found = await db.scalar(
        select(
            exists().where(
                Document.owner_id == user_id,
                Document.paperless_document_id == paperless_id,
                DocumentExport.document_id == Document.id,
                DocumentExport.instance_id == instance_id,
                DocumentExport.paperless_document_id == paperless_id,
                DocumentExport.status == ExportStatus.COMPLETED.value,
            )
        )
    )
    return bool(found)


async def context(
    db: AsyncSession,
    user_id: uuid.UUID,
    instance_id: uuid.UUID,
    paperless_id: int,
    box: SecretBox | None,
    *,
    exported: bool = False,
) -> Context:
    """Access to one Paperless-ngx document, always through the user's own connection.

    The document must be in the user's own cache (synced invoice or task), or, with
    ``exported``, one the user transferred there with DIGARTA (0.6.5). Anything else, including
    the same ID on another instance, is ``ObjectNotFoundError``.
    """
    row = (
        await db.execute(
            select(PaperlessConnection, PaperlessInstance, InvoiceSettings)
            .join(PaperlessInstance, PaperlessInstance.id == PaperlessConnection.instance_id)
            .outerjoin(InvoiceSettings, InvoiceSettings.instance_id == PaperlessInstance.id)
            .where(
                PaperlessConnection.user_id == user_id,
                PaperlessConnection.instance_id == instance_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise ObjectNotFoundError
    connection, instance, settings = row
    cached = await db.scalar(
        select(
            exists().where(
                InvoiceDocument.connection_id == connection.id,
                InvoiceDocument.paperless_id == paperless_id,
            )
        )
    )
    allowed = settings is not None and bool(cached)
    if not allowed and exported:
        allowed = await _exported_by(db, user_id, instance_id, paperless_id)
    if not allowed:
        raise ObjectNotFoundError  # not a document of this user (or not synced yet)
    if box is None:
        raise InvoiceEditError("encryption_unavailable")
    try:
        token = decrypt_token(box, connection)
    except DecryptionError:
        raise InvoiceEditError(TOKEN_UNREADABLE) from None
    return Context(connection, instance, settings, token)


def invoice_settings(ctx: Context) -> InvoiceSettings:
    """Invoice routes need the settings (the cache only exists with them)."""
    if ctx.settings is None:
        raise ObjectNotFoundError
    return ctx.settings


@dataclass(frozen=True)
class Current:
    item: dict[str, object]  # validated, as in the cache
    modified: str
    raw: dict[str, object]  # the answer of Paperless-ngx, for sending fields back untouched


async def fetch_current(
    client: OutboundClient, ctx: Context, paperless_id: int, fields: str = FIELDS
) -> Current:
    try:
        body, _ = await get_json(
            client,
            ctx.instance.base_url,
            f"documents/{paperless_id}/",
            ctx.token,
            {"fields": fields},
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    item = parse_document(body)
    modified = body.get("modified") if isinstance(body, dict) else None
    if (
        not isinstance(body, dict)
        or item is None
        or not isinstance(modified, str)
        or item["paperless_id"] != paperless_id
    ):
        raise InvoiceEditError(OutboundErrorCode.INVALID_RESPONSE.value)
    return Current(item=item, modified=modified, raw=body)


def raw_fields(raw: Mapping[str, object]) -> dict[int, object]:
    """Custom field values exactly as Paperless-ngx sent them (also values DIGARTA cannot show)."""
    values: dict[int, object] = {}
    entries = raw.get("custom_fields")
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict):
            key = entry.get("field")
            if isinstance(key, int) and not isinstance(key, bool):
                values[key] = entry.get("value")
    return values


def merged_fields(
    raw: Mapping[str, object],
    changes: Mapping[int, object],
    removed: frozenset[int] = frozenset(),
) -> list[dict[str, object]]:
    """The full ``custom_fields`` list for a PATCH (Paperless-ngx replaces the list): every
    field of the document unchanged, except ``changes`` and ``removed``."""
    values = {k: v for k, v in raw_fields(raw).items() if k not in removed}
    values.update(changes)
    return [{"field": k, "value": v} for k, v in sorted(values.items())]


async def fetch(
    client: OutboundClient, ctx: Context, paperless_id: int
) -> tuple[dict[str, object], str]:
    current = await fetch_current(client, ctx, paperless_id)
    return current.item, current.modified


async def _detail(
    db: AsyncSession, ctx: Context, item: dict[str, object], modified: str
) -> InvoiceDetail:
    metadata = list(
        await db.scalars(
            select(PaperlessMetadata)
            .where(PaperlessMetadata.connection_id == ctx.connection.id)
            .order_by(PaperlessMetadata.name, PaperlessMetadata.id)
        )
    )
    fields = item["custom_fields"]
    return InvoiceDetail(
        instance=ctx.instance,
        settings=invoice_settings(ctx),
        paperless_id=int(str(item["paperless_id"])),
        title=str(item["title"]),
        modified=modified,
        correspondent=item["correspondent_id"]
        if isinstance(item["correspondent_id"], int)
        else None,
        custom_fields=fields if isinstance(fields, list) else [],
        definitions=[m for m in metadata if m.kind == MetadataKind.CUSTOM_FIELD],
        correspondents=[m for m in metadata if m.kind == MetadataKind.CORRESPONDENT],
    )


async def load(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> InvoiceDetail:
    """The document as Paperless-ngx has it now (live, not from the cache)."""
    ctx = await context(db, principal.user_id, instance_id, paperless_id, box)
    item, modified = await fetch(client, ctx, paperless_id)
    return await _detail(db, ctx, item, modified)


@dataclass(frozen=True)
class DocumentChanges:
    """What the user wants: ``values`` holds top-level fields of ``EDITABLE`` (a missing key is
    unchanged), ``custom_fields`` the custom fields to set and ``removed_fields`` the ones to
    remove. Indexes of ``tags`` and ``custom_fields`` are the ones errors refer to."""

    values: Mapping[str, object] = field(default_factory=dict)
    custom_fields: Sequence[CustomFieldValue] = ()
    removed_fields: frozenset[int] = frozenset()
    # True: ``custom_fields`` is the whole form; a field DIGARTA can show that is missing there
    # was removed by the user. Values DIGARTA cannot show are never removed this way.
    replace_fields: bool = False


@dataclass(frozen=True)
class Saved:
    current: Current
    changed: int  # number of changed fields; 0: nothing was sent
    # 0.7.0: names of the changed fields (``title``, ``custom_fields.<id>`` …), no values.
    fields: tuple[str, ...] = ()


def _top_level(raw: Mapping[str, object], name: str) -> object:
    """A top-level field of the document as DIGARTA compares it."""
    value = raw.get(name)
    if name == "created":
        return value[:10] if isinstance(value, str) else None
    if name == "tags":
        return sorted(v for v in value if isinstance(v, int)) if isinstance(value, list) else []
    if name == "title":
        return value if isinstance(value, str) else ""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _wanted(name: str, value: object) -> object:
    if name == "created":
        return value.isoformat() if isinstance(value, dt.date) else None
    if name == "tags":
        return sorted(set(value)) if isinstance(value, list | tuple) else []
    return value


def _relevant(
    error: FieldError,
    changed_keys: set[str],
    old_tags: set[int],
    tags: Sequence[int],
    changed_fields: set[int],
) -> bool:
    """Only changed values are checked: values that were there already stay as they are, even
    if DIGARTA does not know them (for example a tag the user cannot see)."""
    path = error.field
    if path in {"correspondent", "document_type", "title"}:
        return path in changed_keys
    if path.startswith("tags["):
        index = int(path[5:].split("]")[0])
        return "tags" in changed_keys and tags[index] not in old_tags
    if path.startswith("custom_fields[") and error.code != "duplicate":
        index = int(path[len("custom_fields[") :].split("]")[0])
        return index in changed_fields
    return True


async def save_document(
    db: AsyncSession,
    principal: Principal,
    ctx: Context,
    paperless_id: int,
    changes: DocumentChanges,
    *,
    modified: str,
    client: OutboundClient,
    action: str,
) -> Saved:
    """Write ``changes`` to Paperless-ngx if the document is still at ``modified``.

    Raises ``InvoiceEditError``: conflict (changed meanwhile), invalid_metadata (with
    ``errors``), or a Paperless-ngx code. The cache row is updated only after Paperless-ngx
    confirmed the change.
    """
    unknown = set(changes.values) - set(EDITABLE)
    if unknown:  # callers build changes from validated requests; never pass anything else
        raise ValueError(f"not editable: {sorted(unknown)}")
    instance_id = ctx.instance.id
    try:
        known = await known_metadata(db, principal.user_id, instance_id)
    except RevisionError as exc:
        raise InvoiceEditError(exc.reason) from None
    current = await fetch_current(client, ctx, paperless_id, DOCUMENT_FIELDS)
    if current.modified != modified:
        raise InvoiceEditError("conflict")

    body: dict[str, object] = {}
    for name, value in changes.values.items():
        wanted = _wanted(name, value)
        if _top_level(current.raw, name) != wanted:
            body[name] = wanted
    old_values = raw_fields(current.raw)
    set_values: dict[int, object] = {}
    changed_indexes: set[int] = set()
    for index, entry in enumerate(changes.custom_fields):
        if entry.field not in old_values or old_values[entry.field] != entry.value:
            set_values[entry.field] = entry.value
            changed_indexes.add(index)
    to_remove = set(changes.removed_fields)
    if changes.replace_fields:
        shown = current.item["custom_fields"]
        sent = {entry.field for entry in changes.custom_fields}
        to_remove |= {
            int(str(f["field"])) for f in (shown if isinstance(shown, list) else [])
        } - sent
    removed = frozenset(f for f in to_remove if f in old_values) - set(set_values)

    title = changes.values.get("title")
    tags = list(changes.values.get("tags") or [])  # type: ignore[call-overload]
    try:
        content = RevisionContent(
            instance_id=instance_id,
            title=title if isinstance(title, str) and title else "-",
            correspondent=body.get("correspondent"),
            document_type=body.get("document_type"),
            tags=tags,
            custom_fields=list(changes.custom_fields),
        )
    except ValueError:
        raise InvoiceEditError("invalid_metadata") from None
    old_tags = set(_top_level(current.raw, "tags"))  # type: ignore[call-overload]
    errors = [
        e
        for e in validate(content, known)
        if _relevant(e, set(body), old_tags, tags, changed_indexes)
    ]
    if errors:
        raise InvoiceEditError("invalid_metadata", errors)

    if set_values or removed:
        body["custom_fields"] = merged_fields(current.raw, set_values, removed)
    changed = len(body) - int("custom_fields" in body) + len(set_values) + len(removed)
    if not body:
        return Saved(current=current, changed=0)
    names = tuple(
        sorted(
            [k for k in body if k != "custom_fields"]
            + [f"custom_fields.{f}" for f in [*set_values, *removed]]
        )
    )
    try:
        answer = await send_json(
            client, ctx.instance.base_url, "PATCH", f"documents/{paperless_id}/", ctx.token, body
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    item = parse_document(answer)
    new_modified = answer.get("modified") if isinstance(answer, dict) else None
    if not isinstance(answer, dict) or item is None or not isinstance(new_modified, str):
        raise InvoiceEditError(OutboundErrorCode.INVALID_RESPONSE.value)
    # The lists show the new values right away (a sync may have replaced the row meanwhile).
    await db.execute(
        update(InvoiceDocument)
        .where(
            InvoiceDocument.connection_id == ctx.connection.id,
            InvoiceDocument.paperless_id == paperless_id,
        )
        .values(
            title=item["title"],
            correspondent_id=item["correspondent_id"],
            document_type_id=item["document_type_id"],
            created=item["created"],
            custom_fields=item["custom_fields"],
            modified=item["modified"],
        )
    )
    await record_event(
        db,
        action=action,
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_document",
        object_id=f"{instance_id}:{paperless_id}",
        details={"count": changed},
    )
    await db.commit()
    return Saved(
        current=Current(item=item, modified=new_modified, raw=answer), changed=changed, fields=names
    )


async def save(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    *,
    modified: str,
    correspondent: int | None,
    custom_fields: list[CustomFieldValue],
    box: SecretBox | None,
    client: OutboundClient,
    now: datetime,
) -> InvoiceDetail:
    """The invoice editor: correspondent and invoice fields; every other field stays."""
    del now  # kept for the API signature
    ctx = await context(db, principal.user_id, instance_id, paperless_id, box)
    invoice_settings(ctx)
    saved = await save_document(
        db,
        principal,
        ctx,
        paperless_id,
        DocumentChanges(values={"correspondent": correspondent}, custom_fields=custom_fields),
        modified=modified,
        client=client,
        action="invoice.update",
    )
    return await _detail(db, ctx, saved.current.item, saved.current.modified)
