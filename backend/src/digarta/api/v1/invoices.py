"""Invoices (0.2.0, ADR-0013): admin configuration (FR-57) and the user's list (FR-58)."""

import datetime as dt
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from digarta.api.v1.paperless import get_outbound_client, get_secret_box
from digarta.auth.dependencies import AdminPrincipal, CurrentPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.crypto import SecretBox
from digarta.documents.metadata import CustomFieldValue
from digarta.invoices import bulk, editing, listing, taskdetail
from digarta.invoices import settings as invoice_settings
from digarta.invoices import sync as invoice_sync
from digarta.invoices import view as invoice_view
from digarta.invoices.settings import FieldRole, InvoiceSettingsError, SettingsView, field_id
from digarta.outbound.client import OutboundClient

admin_router = APIRouter(prefix="/api/v1/admin/paperless-instances", tags=["admin"])
router = APIRouter(prefix="/api/v1/invoices", tags=["invoices"])
# Registered before ``router``: "/view" must not be taken for an instance ID.
view_router = APIRouter(prefix="/api/v1/invoices", tags=["invoices"])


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
    due_on: int | None = None
    task: int | None = Field(default=None, description="Boolean field marking tasks (0.6.0)")
    invoice: int | None = Field(
        default=None,
        description="Boolean field marking invoices besides their type (0.10.0): a document is "
        "an invoice if its type is chosen OR this field is yes",
    )


class InvoiceSettingsInfo(BaseModel):
    instance_id: uuid.UUID
    connected: bool = Field(description="The admin has an own connection (needed to choose)")
    document_type_ids: list[int]
    only_open: bool
    fields: InvoiceFields
    document_types: list[NamedOption] = Field(description="From the admin's own cache")
    custom_fields: list[FieldOption] = Field(description="From the admin's own cache")
    field_problems: dict[FieldRole, Literal["missing", "wrong_type"]] = Field(
        default_factory=dict,
        description="Mapped fields the admin's cache does not have (deleted or not visible) or "
        "that have another type (0.10.0)",
    )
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
            field_problems=cast(
                "dict[FieldRole, Literal['missing', 'wrong_type']]", data.field_problems()
            ),
            updated_at=s.updated_at,
        )


_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown instance"},
    409: {
        "description": "not_connected, unknown_document_type, wrong_field, same_field, "
        "field_exists, not_creatable, "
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


class NamedRef(BaseModel):
    id: int
    name: str


class InvoiceItem(BaseModel):
    instance_id: uuid.UUID
    instance_name: str
    paperless_id: int
    paperless_url: str
    title: str
    correspondent: NamedRef | None
    document_type: NamedRef | None
    created: dt.date | None
    paid: bool
    amount: str | None = Field(description="Paperless-ngx monetary value, e.g. EUR12.50")
    payment_method: str | None
    paid_on: str | None
    due_on: dt.date | None = None
    due_state: listing.DueState = Field(
        default=listing.DueState.NONE, description="none, upcoming, today, overdue or paid"
    )


class OpenTotal(BaseModel):
    currency: str
    amount: str = Field(description="Exact decimal sum, e.g. 1234.50 (never a float)")
    count: int


class InvoiceSyncInfo(BaseModel):
    instance_id: uuid.UUID
    instance_name: str
    synced_at: datetime | None
    syncing: bool
    error_code: str | None
    truncated: bool


class InvoiceList(BaseModel):
    items: list[InvoiceItem] = Field(description="Only the requested page")
    total: int = Field(description="Invoices matching the filters, over all pages")
    page: int = Field(description="The page returned (the last one if the request was beyond)")
    page_size: int
    open_totals: list[OpenTotal] = Field(
        description="Sum of the open invoices among the filtered ones, one entry per currency"
    )
    open_without_amount: int = Field(description="Open filtered invoices without an amount")
    correspondents: list[NamedRef] = Field(description="Filter choices over all own invoices")
    document_types: list[NamedRef] = Field(description="Filter choices over all own invoices")
    syncs: list[InvoiceSyncInfo] = Field(
        description="One entry per own connection whose instance has invoice types configured"
    )


def _syncs(rows: list[listing.SyncRow] | tuple[listing.SyncRow, ...]) -> list[InvoiceSyncInfo]:
    return [
        InvoiceSyncInfo(
            instance_id=r.instance_id,
            instance_name=r.instance_name,
            synced_at=r.synced_at,
            syncing=r.requested_at is not None
            and (r.synced_at is None or r.requested_at > r.synced_at)
            and r.error_code is None,
            error_code=r.error_code,
            truncated=r.truncated,
        )
        for r in rows
    ]


@router.get("", response_model=InvoiceList)
async def list_invoices(
    principal: CurrentPrincipal,
    db: DbSession,
    correspondent: int | None = None,
    document_type: int | None = None,
    instance: uuid.UUID | None = None,
    paid: listing.PaidFilter = listing.PaidFilter.ALL,
    due: listing.DueFilter = listing.DueFilter.ALL,
    sort: listing.SortOrder = listing.SortOrder.CREATED,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    page_size: Annotated[int, Query(description="25, 50 or 100")] = 25,
    today: Annotated[
        dt.date | None, Query(description="The user's calendar day (for due states); default UTC")
    ] = None,
) -> InvoiceList:
    """One page of the invoices from the user's own connections (cached; see POST /sync)."""
    if page_size not in listing.PAGE_SIZES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "page_size must be 25, 50 or 100"
        )
    result = await listing.list_invoices(
        db,
        principal.user_id,
        correspondent_id=correspondent,
        document_type_id=document_type,
        instance_id=instance,
        paid=paid,
        due=due,
        sort=sort,
        page=page,
        page_size=page_size,
        today=today,
    )
    items = [
        InvoiceItem(
            instance_id=r.instance_id,
            instance_name=r.instance_name,
            paperless_id=r.paperless_id,
            paperless_url=r.paperless_url,
            title=r.title,
            correspondent=NamedRef(id=r.correspondent.id, name=r.correspondent.name)
            if r.correspondent
            else None,
            document_type=NamedRef(id=r.document_type.id, name=r.document_type.name)
            if r.document_type
            else None,
            created=r.created,
            paid=r.paid,
            amount=r.amount,
            payment_method=r.payment_method,
            paid_on=r.paid_on,
            due_on=r.due_on,
            due_state=r.due_state,
        )
        for r in result.items
    ]
    return InvoiceList(
        items=items,
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        open_totals=[
            OpenTotal(currency=t.currency, amount=f"{t.amount:.2f}", count=t.count)
            for t in result.open_totals
        ],
        open_without_amount=result.open_without_amount,
        correspondents=[NamedRef(id=n.id, name=n.name) for n in result.correspondents],
        document_types=[NamedRef(id=n.id, name=n.name) for n in result.document_types],
        syncs=_syncs(list(await listing.sync_states(db, principal.user_id))),
    )


@router.post("/sync", response_model=list[InvoiceSyncInfo], status_code=status.HTTP_202_ACCEPTED)
async def sync_invoices(
    principal: CurrentPrincipal, db: DbSession, now: Now
) -> list[InvoiceSyncInfo]:
    """Sync all own configured connections now (worker job; poll GET for the result)."""
    await invoice_sync.request_user_sync(db, principal.user_id, now=now)
    return _syncs(list(await listing.sync_states(db, principal.user_id)))


class SelectOptionRef(BaseModel):
    id: str
    label: str


class FieldDefinition(BaseModel):
    id: int
    name: str
    data_type: str
    options: list[SelectOptionRef] = Field(default_factory=list)


class FieldValueInfo(BaseModel):
    field: int
    value: Any = None


class InvoiceDetailInfo(BaseModel):
    instance_id: uuid.UUID
    instance_name: str
    paperless_id: int
    paperless_url: str
    title: str
    modified: str = Field(description="Send it back when saving (conflict check)")
    correspondent: int | None
    custom_fields: list[FieldValueInfo]
    invoice_fields: InvoiceFields
    field_definitions: list[FieldDefinition]
    correspondents: list[NamedRef]
    single_instance: bool = Field(
        default=False, description="The user has only one instance with invoices (hide its name)"
    )
    preview: taskdetail.Preview = Field(
        default=taskdetail.Preview.THUMBNAIL,
        description="thumbnail: the document is shown next to the invoice (GET …/document); "
        "link: only a link to Paperless-ngx (admin setting, 0.10.0)",
    )

    @classmethod
    def of(
        cls,
        d: editing.InvoiceDetail,
        *,
        single_instance: bool = False,
        preview: taskdetail.Preview = taskdetail.Preview.THUMBNAIL,
    ) -> InvoiceDetailInfo:
        def options(details: dict[str, object]) -> list[SelectOptionRef]:
            raw = details.get("select_options")
            if not isinstance(raw, list):
                return []
            return [
                SelectOptionRef(id=str(o["id"]), label=str(o["label"]))
                for o in raw
                if isinstance(o, dict) and "id" in o and "label" in o
            ]

        return cls(
            instance_id=d.instance.id,
            instance_name=d.instance.name,
            paperless_id=d.paperless_id,
            paperless_url=f"{d.instance.base_url.rstrip('/')}/documents/{d.paperless_id}/details",
            title=d.title,
            modified=d.modified,
            correspondent=d.correspondent,
            custom_fields=[
                FieldValueInfo(field=int(str(f["field"])), value=f.get("value"))
                for f in d.custom_fields
            ],
            invoice_fields=InvoiceFields(**{r.value: field_id(d.settings, r) for r in FieldRole}),
            field_definitions=[
                FieldDefinition(
                    id=m.paperless_id,
                    name=m.name,
                    data_type=str(m.details.get("data_type")),
                    options=options(m.details),
                )
                for m in d.definitions
            ],
            correspondents=[NamedRef(id=m.paperless_id, name=m.name) for m in d.correspondents],
            single_instance=single_instance,
            preview=preview,
        )


async def _detail_info(
    db: DbSession, principal: CurrentPrincipal, detail: editing.InvoiceDetail
) -> InvoiceDetailInfo:
    count = len(await invoice_sync.configured_connections(db, principal.user_id))
    return InvoiceDetailInfo.of(
        detail, single_instance=count <= 1, preview=await taskdetail.preview_mode(db)
    )


class SaveInvoice(BaseModel):
    modified: str = Field(max_length=64)
    correspondent: int | None = None
    custom_fields: list[CustomFieldValue] = Field(max_length=100)


_EDIT_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Not an invoice of the user (or not synced yet)"},
    409: {
        "description": "conflict (changed in Paperless-ngx meanwhile), invalid_metadata with "
        "errors, not_connected, metadata_unavailable, encryption_unavailable, "
        "token_unreadable, or a Paperless-ngx code"
    },
}


def _edit_error(exc: editing.InvoiceEditError) -> HTTPException:
    detail: Any = exc.reason
    if exc.errors:
        detail = {
            "code": exc.reason,
            "errors": [{"field": e.field, "code": e.code} for e in exc.errors],
        }
    return HTTPException(status.HTTP_409_CONFLICT, detail)


@router.get(
    "/{instance_id}/{paperless_id}", response_model=InvoiceDetailInfo, responses=_EDIT_ERRORS
)
async def get_invoice(
    instance_id: uuid.UUID,
    paperless_id: int,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> InvoiceDetailInfo:
    """The invoice as Paperless-ngx has it now, with the field definitions for editing."""
    try:
        detail = await editing.load(
            db, principal, instance_id, paperless_id, box=box, client=client
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invoice not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return await _detail_info(db, principal, detail)


@router.put(
    "/{instance_id}/{paperless_id}", response_model=InvoiceDetailInfo, responses=_EDIT_ERRORS
)
async def save_invoice(
    instance_id: uuid.UUID,
    paperless_id: int,
    body: SaveInvoice,
    principal: CurrentPrincipal,
    db: DbSession,
    now: Now,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> InvoiceDetailInfo:
    """Write correspondent and custom fields to Paperless-ngx (only this explicit action)."""
    try:
        detail = await editing.save(
            db,
            principal,
            instance_id,
            paperless_id,
            modified=body.modified,
            correspondent=body.correspondent,
            custom_fields=body.custom_fields,
            box=box,
            client=client,
            now=now,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invoice not found") from None
    except editing.InvoiceEditError as exc:
        raise _edit_error(exc) from None
    return await _detail_info(db, principal, detail)


@router.get(
    "/{instance_id}/{paperless_id}/document",
    response_class=Response,
    responses={
        200: {"content": {"application/pdf": {}}},
        404: {"description": "Not an invoice of the user, or admins allow only links"},
        409: _EDIT_ERRORS[409],
        415: {"description": "unsupported_format: Paperless-ngx has no PDF of the document"},
    },
)
async def get_invoice_document(
    instance_id: uuid.UUID,
    paperless_id: int,
    principal: CurrentPrincipal,
    db: DbSession,
    box: Annotated[SecretBox | None, Depends(get_secret_box)],
    client: Annotated[OutboundClient, Depends(get_outbound_client)],
) -> Response:
    """The invoice document as PDF from Paperless-ngx (0.10.0); never stored or cached."""
    try:
        body = await taskdetail.document_pdf(
            db, principal, instance_id, paperless_id, box=box, client=client
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document not found") from None
    except editing.InvoiceEditError as exc:
        if exc.reason == taskdetail.UNSUPPORTED_FORMAT:
            raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, exc.reason) from None
        raise _edit_error(exc) from None
    return Response(
        content=body,
        media_type="application/pdf",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            # Never rendered by the browser on DIGARTA's origin; PDF.js reads the bytes.
            "Content-Disposition": 'attachment; filename="document.pdf"',
        },
    )


# --- Bulk status change (0.4.0) --------------------------------------------------------------

bulk_router = APIRouter(prefix="/api/v1/invoice-operations", tags=["invoices"])


class InvoiceKey(BaseModel):
    instance_id: uuid.UUID
    paperless_id: int = Field(ge=1, le=2**63 - 1)


class BulkFilter(BaseModel):
    """The filters of the list (GET /api/v1/invoices) for "all filtered invoices"."""

    paid: listing.PaidFilter = listing.PaidFilter.ALL
    due: listing.DueFilter = listing.DueFilter.ALL
    correspondent: int | None = None
    document_type: int | None = None
    instance: uuid.UUID | None = None
    today: dt.date | None = None


class StartBulkOperation(BaseModel):
    action: bulk.BulkAction
    items: list[InvoiceKey] | None = Field(
        default=None, max_length=bulk.MAX_ITEMS, description="Chosen invoices, or …"
    )
    filter: BulkFilter | None = Field(default=None, description="… all filtered invoices")
    exclude: list[InvoiceKey] = Field(
        default_factory=list, max_length=bulk.MAX_ITEMS, description="Only with filter"
    )
    expected_count: int = Field(ge=1, le=bulk.MAX_ITEMS, description="The count the user confirmed")


class FailedInvoice(BaseModel):
    instance_id: uuid.UUID
    paperless_id: int
    title: str
    error_code: str


class BulkOperationInfo(BaseModel):
    id: uuid.UUID
    action: bulk.BulkAction
    created_at: datetime
    finished: bool
    total: int
    pending: int
    updated: int
    unchanged: int = Field(description="Already in the target state")
    failed: int
    failed_items: list[FailedInvoice]

    @classmethod
    def of(cls, v: bulk.OperationView) -> BulkOperationInfo:
        c = v.counts
        return cls(
            id=v.operation.id,
            action=bulk.BulkAction(v.operation.action),
            created_at=v.operation.created_at,
            finished=v.operation.finished_at is not None,
            total=v.total,
            pending=c[bulk.ItemOutcome.PENDING],
            updated=c[bulk.ItemOutcome.UPDATED],
            unchanged=c[bulk.ItemOutcome.UNCHANGED],
            failed=c[bulk.ItemOutcome.FAILED],
            failed_items=[
                FailedInvoice(
                    instance_id=f.instance_id,
                    paperless_id=f.paperless_id,
                    title=f.title,
                    error_code=f.error_code,
                )
                for f in v.failed
            ],
        )


_BULK_ERRORS: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown operation (or one of another user)"},
    409: {
        "description": "empty, too_many, selection_changed (with count), operation_running, "
        "not_finished, nothing_to_retry"
    },
    422: {"description": "Neither or both of items and filter, or exclude without filter"},
}


def _bulk_error(exc: bulk.BulkError) -> HTTPException:
    detail: Any = exc.reason
    if exc.count is not None:
        detail = {"code": exc.reason, "count": exc.count}
    return HTTPException(status.HTTP_409_CONFLICT, detail)


@bulk_router.post(
    "",
    response_model=BulkOperationInfo,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_BULK_ERRORS,
)
async def start_bulk_operation(
    body: StartBulkOperation, principal: CurrentPrincipal, db: DbSession, now: Now
) -> BulkOperationInfo:
    """Mark the chosen (or all filtered) own invoices as paid or open in Paperless-ngx.

    Only the user's own cached invoices count; the confirmed ``expected_count`` must match the
    resolved list, so nothing that appeared meanwhile is changed. A worker processes it; poll
    GET for the result.
    """
    if (body.items is None) == (body.filter is None) or (body.exclude and body.filter is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "items_or_filter")
    exclude = {(k.instance_id, k.paperless_id) for k in body.exclude}
    if body.filter is not None:
        f = body.filter
        rows = await listing.filtered_rows(
            db,
            principal.user_id,
            correspondent_id=f.correspondent,
            document_type_id=f.document_type,
            instance_id=f.instance,
            paid=f.paid,
            due=f.due,
            today=f.today,
        )
    else:
        wanted = {(k.instance_id, k.paperless_id) for k in body.items or []}
        rows = [
            r
            for r in await listing.filtered_rows(db, principal.user_id)
            if (r.instance_id, r.paperless_id) in wanted
        ]
    try:
        operation_id = await bulk.start(
            db,
            principal.user_id,
            body.action,
            bulk.select_rows(rows, exclude),
            expected_count=body.expected_count,
            now=now,
        )
    except bulk.BulkError as exc:
        raise _bulk_error(exc) from None
    return BulkOperationInfo.of(await bulk.view(db, principal.user_id, operation_id))


@bulk_router.get("/{operation_id}", response_model=BulkOperationInfo, responses=_BULK_ERRORS)
async def get_bulk_operation(
    operation_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> BulkOperationInfo:
    try:
        return BulkOperationInfo.of(await bulk.view(db, principal.user_id, operation_id))
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "operation not found") from None


@bulk_router.post(
    "/{operation_id}/retry",
    response_model=BulkOperationInfo,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_BULK_ERRORS,
)
async def retry_bulk_operation(
    operation_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession, now: Now
) -> BulkOperationInfo:
    """Run the failed invoices of a finished operation again (those still accessible)."""
    try:
        keys = await bulk.failed_keys(db, principal.user_id, operation_id)
        previous = await bulk.view(db, principal.user_id, operation_id)
        rows = [
            r
            for r in await listing.filtered_rows(db, principal.user_id)
            if (r.instance_id, r.paperless_id) in keys
        ]
        new_id = await bulk.start(
            db,
            principal.user_id,
            bulk.BulkAction(previous.operation.action),
            rows,
            expected_count=None,
            now=now,
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "operation not found") from None
    except bulk.BulkError as exc:
        raise _bulk_error(exc) from None
    return BulkOperationInfo.of(await bulk.view(db, principal.user_id, new_id))


# --- Personal list columns (0.4.0) -----------------------------------------------------------

InvoiceColumn = Literal[
    "title",
    "correspondent",
    "type",
    "date",
    "amount",
    "due",
    "status",
    "method",
    "paid_on",
    "instance",
]


class InvoiceViewInfo(BaseModel):
    columns: list[InvoiceColumn] = Field(description="The user's columns, in order")
    is_default: bool
    default_columns: list[InvoiceColumn]
    available: list[InvoiceColumn] = Field(description="Every column that can be chosen")
    status: listing.PaidFilter = Field(
        default=listing.PaidFilter.ALL,
        description='The last chosen status filter (0.9.0); "all" if none or unknown',
    )


class SaveInvoiceView(BaseModel):
    columns: list[InvoiceColumn] | None = Field(
        max_length=len(invoice_view.COLUMNS), description="null restores the default"
    )


async def _view_info(db: DbSession, user_id: uuid.UUID) -> InvoiceViewInfo:
    chosen, is_default = await invoice_view.columns(db, user_id)
    return InvoiceViewInfo(
        columns=cast("list[InvoiceColumn]", chosen),
        is_default=is_default,
        default_columns=cast("list[InvoiceColumn]", list(invoice_view.DEFAULT_COLUMNS)),
        available=cast("list[InvoiceColumn]", list(invoice_view.COLUMNS)),
        status=await invoice_view.status(db, user_id),
    )


@view_router.get("/view", response_model=InvoiceViewInfo)
async def get_invoice_view(principal: CurrentPrincipal, db: DbSession) -> InvoiceViewInfo:
    """The columns of the invoice list chosen by the current user (default if none)."""
    return await _view_info(db, principal.user_id)


@view_router.put(
    "/view",
    response_model=InvoiceViewInfo,
    responses={422: {"description": "unknown_column, duplicate_column or title_required"}},
)
async def save_invoice_view(
    body: SaveInvoiceView, principal: CurrentPrincipal, db: DbSession
) -> InvoiceViewInfo:
    """Store the current user's own columns (only theirs); ``null`` restores the default."""
    try:
        await invoice_view.save(db, principal.user_id, body.columns)
    except invoice_view.ViewError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.reason) from None
    return await _view_info(db, principal.user_id)


class SaveInvoiceStatus(BaseModel):
    status: listing.PaidFilter = Field(description='all, open or paid; "all" is the reset')


@view_router.put("/view/status", response_model=InvoiceViewInfo)
async def save_invoice_status(
    body: SaveInvoiceStatus, principal: CurrentPrincipal, db: DbSession
) -> InvoiceViewInfo:
    """Remember the current user's status filter of the invoice list (only theirs)."""
    await invoice_view.save_status(db, principal.user_id, body.status)
    return await _view_info(db, principal.user_id)
