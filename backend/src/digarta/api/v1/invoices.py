"""Invoices (0.2.0, ADR-0013): admin configuration per Paperless-ngx instance (FR-57)."""

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from digarta.api.v1.paperless import get_outbound_client, get_secret_box
from digarta.auth.dependencies import AdminPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.invoices import settings as invoice_settings
from digarta.invoices.settings import FieldRole, InvoiceSettingsError, SettingsView, field_id
from digarta.outbound.client import OutboundClient

admin_router = APIRouter(prefix="/api/v1/admin/paperless-instances", tags=["admin"])


class NamedOption(BaseModel):
    id: int
    name: str


class FieldOption(BaseModel):
    id: int
    name: str
    data_type: str


class InvoiceFields(BaseModel):
    paid: int | None = None
    payment_method: int | None = None
    amount: int | None = None
    paid_on: int | None = None


class InvoiceSettingsInfo(BaseModel):
    instance_id: uuid.UUID
    connected: bool = Field(description="The admin has an own connection (needed to choose)")
    document_type_ids: list[int]
    only_open: bool
    fields: InvoiceFields
    document_types: list[NamedOption] = Field(description="From the admin's own cache")
    custom_fields: list[FieldOption] = Field(description="From the admin's own cache")
    updated_at: datetime | None = None

    @classmethod
    def of(cls, data: SettingsView) -> InvoiceSettingsInfo:
        s = data.settings
        return cls(
            instance_id=s.instance_id,
            connected=data.connected,
            document_type_ids=list(s.document_type_ids),
            only_open=s.only_open,
            fields=InvoiceFields(**{role.value: field_id(s, role) for role in FieldRole}),
            document_types=[
                NamedOption(id=i.paperless_id, name=i.name) for i in data.document_types
            ],
            custom_fields=[
                FieldOption(
                    id=i.paperless_id, name=i.name, data_type=str(i.details.get("data_type"))
                )
                for i in data.custom_fields
            ],
            updated_at=s.updated_at,
        )


_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown instance"},
    409: {
        "description": "not_connected, unknown_document_type, wrong_field, "
        "encryption_unavailable, token_unreadable, or a Paperless-ngx error code "
        "(permission_denied, rejected, token_rejected, …)"
    },
}
PATH = "/{instance_id}/invoice-settings"


def _conflict(exc: InvoiceSettingsError) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, exc.reason)


@admin_router.get(PATH, response_model=InvoiceSettingsInfo, responses=_ERRORS)
async def get_invoice_settings(
    instance_id: uuid.UUID, principal: AdminPrincipal, db: DbSession
) -> InvoiceSettingsInfo:
    try:
        return InvoiceSettingsInfo.of(await invoice_settings.view(db, principal, instance_id))
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found") from None


class UpdateInvoiceSettings(BaseModel):
    document_type_ids: list[int] = Field(max_length=100)
    only_open: bool = True
    fields: InvoiceFields


@admin_router.put(PATH, response_model=InvoiceSettingsInfo, responses=_ERRORS)
async def update_invoice_settings(
    instance_id: uuid.UUID,
    body: UpdateInvoiceSettings,
    principal: AdminPrincipal,
    db: DbSession,
    now: Now,
) -> InvoiceSettingsInfo:
    try:
        data = await invoice_settings.update(
            db,
            principal,
            instance_id,
            document_type_ids=body.document_type_ids,
            only_open=body.only_open,
            fields={role: getattr(body.fields, role.value) for role in FieldRole},
            now=now,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found") from None
    except InvoiceSettingsError as exc:
        raise _conflict(exc) from None
    return InvoiceSettingsInfo.of(data)


@admin_router.post(PATH + "/fields/{role}", response_model=InvoiceSettingsInfo, responses=_ERRORS)
async def create_invoice_field(
    instance_id: uuid.UUID,
    role: FieldRole,
    principal: AdminPrincipal,
    db: DbSession,
    now: Now,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> InvoiceSettingsInfo:
    """Create the field in Paperless-ngx with the admin's own connection and map it."""
    try:
        data = await invoice_settings.create_field(
            db, principal, instance_id, role, box=box, client=client, now=now
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found") from None
    except InvoiceSettingsError as exc:
        raise _conflict(exc) from None
    return InvoiceSettingsInfo.of(data)
