"""Editing an invoice and writing it back to Paperless-ngx (FR-59, ADR-0013).

Only documents in the user's own invoice cache can be edited, always through the user's own
connection. Values are validated like the review form (#28). Before writing, the document is
loaded again: if ``modified`` differs from the value the edit started from, nothing is written
(conflict). Paperless-ngx replaces the whole ``custom_fields`` list on PATCH, so DIGARTA sends
every field of the document.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.documents.metadata import CustomFieldValue, FieldError, RevisionContent, validate
from digarta.documents.revisions import RevisionError, known_metadata
from digarta.invoices.models import InvoiceDocument, InvoiceSettings
from digarta.invoices.sync import parse_document
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, get_json, send_json
from digarta.paperless.connections import TOKEN_UNREADABLE, decrypt_token
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata

FIELDS = "id,title,correspondent,document_type,created,modified,custom_fields"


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
class _Context:
    connection: PaperlessConnection
    instance: PaperlessInstance
    settings: InvoiceSettings
    token: str


async def _context(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    box: SecretBox | None,
) -> _Context:
    row = (
        await db.execute(
            select(PaperlessConnection, PaperlessInstance, InvoiceSettings)
            .join(PaperlessInstance, PaperlessInstance.id == PaperlessConnection.instance_id)
            .join(InvoiceSettings, InvoiceSettings.instance_id == PaperlessInstance.id)
            .join(
                InvoiceDocument,
                (InvoiceDocument.connection_id == PaperlessConnection.id)
                & (InvoiceDocument.paperless_id == paperless_id),
            )
            .where(
                PaperlessConnection.user_id == principal.user_id,
                PaperlessConnection.instance_id == instance_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise ObjectNotFoundError  # not an invoice of this user (or not synced yet)
    connection, instance, settings = row
    if box is None:
        raise InvoiceEditError("encryption_unavailable")
    try:
        token = decrypt_token(box, connection)
    except DecryptionError:
        raise InvoiceEditError(TOKEN_UNREADABLE) from None
    return _Context(connection, instance, settings, token)


async def _fetch(
    client: OutboundClient, ctx: _Context, paperless_id: int
) -> tuple[dict[str, object], str]:
    try:
        body, _ = await get_json(
            client,
            ctx.instance.base_url,
            f"documents/{paperless_id}/",
            ctx.token,
            {"fields": FIELDS},
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    item = parse_document(body)
    modified = body.get("modified") if isinstance(body, dict) else None
    if item is None or not isinstance(modified, str) or item["paperless_id"] != paperless_id:
        raise InvoiceEditError(OutboundErrorCode.INVALID_RESPONSE.value)
    return item, modified


async def _detail(
    db: AsyncSession, ctx: _Context, item: dict[str, object], modified: str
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
        settings=ctx.settings,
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
    ctx = await _context(db, principal, instance_id, paperless_id, box)
    item, modified = await _fetch(client, ctx, paperless_id)
    return await _detail(db, ctx, item, modified)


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
    ctx = await _context(db, principal, instance_id, paperless_id, box)
    try:
        known = await known_metadata(db, principal.user_id, instance_id)
    except RevisionError as exc:
        raise InvoiceEditError(exc.reason) from None
    errors = validate(
        RevisionContent(
            instance_id=instance_id,
            title="invoice",
            correspondent=correspondent,
            custom_fields=custom_fields,
        ),
        known,
    )
    if errors:
        raise InvoiceEditError("invalid_metadata", errors)
    current, current_modified = await _fetch(client, ctx, paperless_id)
    if current_modified != modified:
        raise InvoiceEditError("conflict")
    # Every existing field is sent again (PATCH replaces the list); the edit wins.
    values: dict[int, object] = {}
    existing = current["custom_fields"]
    for entry in existing if isinstance(existing, list) else []:
        values[int(str(entry["field"]))] = entry["value"]
    changed = sum(1 for f in custom_fields if values.get(f.field, ...) != f.value)
    changed += int(current["correspondent_id"] != correspondent)
    for entry_ in custom_fields:
        values[entry_.field] = entry_.value
    body = {
        "correspondent": correspondent,
        "custom_fields": [{"field": k, "value": v} for k, v in sorted(values.items())],
    }
    try:
        answer = await send_json(
            client, ctx.instance.base_url, "PATCH", f"documents/{paperless_id}/", ctx.token, body
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    item = parse_document(answer)
    new_modified = answer.get("modified") if isinstance(answer, dict) else None
    if item is None or not isinstance(new_modified, str):
        raise InvoiceEditError(OutboundErrorCode.INVALID_RESPONSE.value)
    # The list shows the new values right away (a sync may have replaced the row meanwhile).
    await db.execute(
        update(InvoiceDocument)
        .where(
            InvoiceDocument.connection_id == ctx.connection.id,
            InvoiceDocument.paperless_id == paperless_id,
        )
        .values(
            correspondent_id=item["correspondent_id"],
            custom_fields=item["custom_fields"],
            modified=item["modified"],
        )
    )
    await record_event(
        db,
        action="invoice.update",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_document",
        object_id=f"{instance_id}:{paperless_id}",
        details={"count": changed},
    )
    await db.commit()
    return await _detail(db, ctx, item, new_modified)
