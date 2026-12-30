"""Admin configuration of invoices per Paperless-ngx instance (FR-57, ADR-0013).

Choices are validated against the admin's own metadata cache of that instance, because IDs
differ between instances. Creating a field uses the admin's own connection; without one, or
when Paperless-ngx refuses (403), the error is reported and nothing else happens.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.invoices.models import InvoiceSettings
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless import cache
from digarta.paperless.api import PaperlessError, send_json
from digarta.paperless.connections import decrypt_token
from digarta.paperless.metadata import MetadataKind, parse_item
from digarta.paperless.models import PaperlessInstance, PaperlessMetadata


class FieldRole(StrEnum):
    PAID = "paid"
    PAYMENT_METHOD = "payment_method"
    AMOUNT = "amount"
    PAID_ON = "paid_on"
    DUE_ON = "due_on"
    TASK = "task"  # 0.6.0: true = the document needs an action
    INVOICE = "invoice"  # 0.10.0: true = the document is an invoice, whatever its type


DATA_TYPES: Final = {
    FieldRole.PAID: "boolean",
    FieldRole.PAYMENT_METHOD: "select",
    FieldRole.AMOUNT: "monetary",
    FieldRole.PAID_ON: "date",
    FieldRole.DUE_ON: "date",
    FieldRole.TASK: "boolean",
    FieldRole.INVOICE: "boolean",
}
COLUMNS: Final = {
    FieldRole.PAID: "paid_field_id",
    FieldRole.PAYMENT_METHOD: "payment_method_field_id",
    FieldRole.AMOUNT: "amount_field_id",
    FieldRole.PAID_ON: "paid_on_field_id",
    FieldRole.DUE_ON: "due_on_field_id",
    FieldRole.TASK: "task_field_id",
    FieldRole.INVOICE: "invoice_field_id",
}
# Created fields (decided by the PO): names, select options and the default currency. The
# invoice field (0.10.0) is never created: admins choose their own field, its name is theirs.
NEW_FIELDS: Final[dict[FieldRole, dict[str, object]]] = {
    FieldRole.PAID: {"name": "Bezahlt", "data_type": "boolean"},
    FieldRole.PAYMENT_METHOD: {
        "name": "Zahlungsart",
        "data_type": "select",
        "extra_data": {
            "select_options": [
                {"label": label}
                for label in ("Überweisung", "Lastschrift", "Karte", "PayPal", "Bar")
            ]
        },
    },
    FieldRole.AMOUNT: {
        "name": "Betrag",
        "data_type": "monetary",
        "extra_data": {"default_currency": "EUR"},
    },
    FieldRole.PAID_ON: {"name": "Bezahlt am", "data_type": "date"},
    FieldRole.DUE_ON: {"name": "Zahlungsziel", "data_type": "date"},
    FieldRole.TASK: {"name": "Task", "data_type": "boolean"},
}


class InvoiceSettingsError(Exception):
    """``reason``: not_connected, unknown_document_type, wrong_field, same_field,
    field_exists, not_creatable, encryption_unavailable,
    token_unreadable, or a Paperless-ngx error code when creating a field."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class SettingsView:
    settings: InvoiceSettings
    connected: bool
    document_types: list[PaperlessMetadata]
    custom_fields: list[PaperlessMetadata]

    def field_problems(self) -> dict[FieldRole, str]:
        """Mapped fields the admin's cache no longer has ("missing", deleted in Paperless-ngx or
        not visible), or with another type ("wrong_type"). A renamed field keeps its ID."""
        by_id = {i.paperless_id: i for i in self.custom_fields}
        problems: dict[FieldRole, str] = {}
        if not self.connected:
            return problems
        for role in FieldRole:
            chosen = field_id(self.settings, role)
            if chosen is None:
                continue
            if chosen not in by_id:
                problems[role] = "missing"
            elif by_id[chosen].details.get("data_type") != DATA_TYPES[role]:
                problems[role] = "wrong_type"
        return problems


def field_id(settings: InvoiceSettings, role: FieldRole) -> int | None:
    value: int | None = getattr(settings, COLUMNS[role])
    return value


async def _settings(db: AsyncSession, instance_id: uuid.UUID) -> InvoiceSettings:
    if await db.get(PaperlessInstance, instance_id) is None:
        raise ObjectNotFoundError
    row = await db.get(InvoiceSettings, instance_id)
    return row or InvoiceSettings(instance_id=instance_id, document_type_ids=[], only_open=True)


async def view(db: AsyncSession, principal: Principal, instance_id: uuid.UUID) -> SettingsView:
    settings = await _settings(db, instance_id)
    try:
        own = await cache.load(db, principal.user_id, instance_id)
    except ObjectNotFoundError:
        return SettingsView(settings, False, [], [])
    return SettingsView(
        settings,
        True,
        [i for i in own.items if i.kind == MetadataKind.DOCUMENT_TYPE],
        [i for i in own.items if i.kind == MetadataKind.CUSTOM_FIELD],
    )


async def update(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    *,
    document_type_ids: list[int],
    only_open: bool,
    fields: dict[FieldRole, int | None],
    now: datetime,
) -> SettingsView:
    current = await view(db, principal, instance_id)
    if not current.connected:
        raise InvoiceSettingsError("not_connected")
    types = {i.paperless_id for i in current.document_types}
    if not set(document_type_ids) <= types:
        raise InvoiceSettingsError("unknown_document_type")
    by_id = {i.paperless_id: i for i in current.custom_fields}
    for role, chosen in fields.items():
        if chosen is not None and (
            chosen not in by_id or by_id[chosen].details.get("data_type") != DATA_TYPES[role]
        ):
            raise InvoiceSettingsError("wrong_field")
    invoice_field = fields.get(FieldRole.INVOICE)
    if invoice_field is not None and invoice_field in {
        fields.get(FieldRole.PAID),
        fields.get(FieldRole.TASK),
    }:
        # One yes/no field cannot mean "invoice" and "paid" (or "task") at the same time.
        raise InvoiceSettingsError("same_field")
    settings = current.settings
    settings.document_type_ids = sorted(set(document_type_ids))
    settings.only_open = only_open
    for role, chosen in fields.items():
        setattr(settings, COLUMNS[role], chosen)
    settings.updated_at, settings.updated_by = now, principal.user_id
    db.add(settings)
    await record_event(
        db,
        action="invoice.settings.update",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_instance",
        object_id=str(instance_id),
        details={"count": len(settings.document_type_ids)},
    )
    await db.commit()
    return await view(db, principal, instance_id)


async def create_field(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    role: FieldRole,
    *,
    box: SecretBox | None,
    client: OutboundClient,
    now: datetime,
) -> SettingsView:
    """Create the field in Paperless-ngx with the admin's own token and map it."""
    if role not in NEW_FIELDS:
        raise InvoiceSettingsError("not_creatable")
    current = await view(db, principal, instance_id)
    own = await cache.load(db, principal.user_id, instance_id) if current.connected else None
    if own is None:
        raise InvoiceSettingsError("not_connected")
    if box is None:
        raise InvoiceSettingsError("encryption_unavailable")
    try:
        token = decrypt_token(box, own.connection)
    except DecryptionError:
        raise InvoiceSettingsError("token_unreadable") from None
    wanted = str(NEW_FIELDS[role]["name"]).casefold()
    if any(i.name.casefold() == wanted for i in current.custom_fields):
        # Never a second field of the same name: the admin maps the existing one instead.
        raise InvoiceSettingsError("field_exists")
    instance = await db.get_one(PaperlessInstance, instance_id)
    try:
        answer = await send_json(
            client, instance.base_url, "POST", "custom_fields/", token, NEW_FIELDS[role]
        )
    except PaperlessError as exc:
        raise InvoiceSettingsError(exc.code) from None
    item = parse_item(MetadataKind.CUSTOM_FIELD, answer)
    if item is None or item.details.get("data_type") != DATA_TYPES[role]:
        raise InvoiceSettingsError(OutboundErrorCode.INVALID_RESPONSE.value)
    existing = await db.scalar(
        select(PaperlessMetadata).where(
            PaperlessMetadata.connection_id == own.connection.id,
            PaperlessMetadata.kind == MetadataKind.CUSTOM_FIELD.value,
            PaperlessMetadata.paperless_id == item.paperless_id,
        )
    )
    if existing is None:  # visible right away, before the next metadata refresh
        db.add(
            PaperlessMetadata(
                connection_id=own.connection.id,
                kind=MetadataKind.CUSTOM_FIELD.value,
                paperless_id=item.paperless_id,
                name=item.name,
                details=item.details,
            )
        )
    settings = current.settings
    setattr(settings, COLUMNS[role], item.paperless_id)
    settings.updated_at, settings.updated_by = now, principal.user_id
    db.add(settings)
    await record_event(
        db,
        action="invoice.field.create",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_instance",
        object_id=str(instance_id),
        details={"field": role.value},
    )
    await db.commit()
    return await view(db, principal, instance_id)
