"""Paperless-ngx instances (admins) and personal connections (every user), ADR-0011.

Web session with CSRF only; API keys are not accepted. Tokens are write-only: no response
contains a token, and error details from Paperless-ngx are reduced to an error code.
"""

import uuid
from datetime import datetime
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, SecretStr, StringConstraints
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.dependencies import AdminPrincipal, AppSettings, CurrentPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.config import Settings
from digarta.core.crypto import SecretBox, SecretKeyError, load_secret_box
from digarta.core.deps import get_app_settings
from digarta.core.throttle import ThrottledError
from digarta.invoices import tasklist
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless import cache, connections, instances
from digarta.paperless.api import (
    MAX_TOKEN_LENGTH,
    TOKEN_PATTERN,
    PaperlessError,
    PaperlessErrorCode,
)
from digarta.paperless.metadata import MetadataKind
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata
from digarta.paperless.tags import clean_name

log = structlog.get_logger(__name__)

router = APIRouter(prefix="/api/v1/paperless", tags=["paperless"])
admin_router = APIRouter(prefix="/api/v1/admin/paperless-instances", tags=["admin"])

InstanceName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
BaseUrl = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]

# Configuration problems the user or admin can fix answer 409; network problems answer 502.
_CONFLICT_CODES = frozenset(
    {
        PaperlessErrorCode.TOKEN_REJECTED,
        PaperlessErrorCode.UNSUPPORTED_VERSION,
        OutboundErrorCode.INVALID_URL,
        OutboundErrorCode.TARGET_BLOCKED,
        OutboundErrorCode.HTTPS_REQUIRED,
    }
)


def get_secret_box(settings: Annotated[Settings, Depends(get_app_settings)]) -> SecretBox | None:
    try:
        return load_secret_box(settings.secret_key_file)
    except SecretKeyError:
        # `digarta serve` refuses to start with a broken key file; this is a fallback.
        log.error("secret key file unusable")
        return None


def get_outbound_client(settings: Annotated[Settings, Depends(get_app_settings)]) -> OutboundClient:
    """Overridden in tests with a client on a fake network."""
    return OutboundClient(
        allowlist=settings.outbound_allowlist, timeout_seconds=settings.outbound_timeout_seconds
    )


Box = Annotated[SecretBox | None, Depends(get_secret_box)]
Client = Annotated[OutboundClient, Depends(get_outbound_client)]


# --- Admin: instances ---------------------------------------------------------------------


class CreateInstanceRequest(BaseModel):
    name: InstanceName
    base_url: BaseUrl = Field(
        description="e.g. https://paperless.example.org or http://paperless:8000"
    )


class UpdateInstanceRequest(BaseModel):
    name: InstanceName | None = None
    base_url: BaseUrl | None = None


class AdminInstanceInfo(BaseModel):
    id: uuid.UUID
    name: str
    base_url: str
    connections: int = Field(description="Number of users connected to this instance")
    created_at: datetime
    updated_at: datetime
    target_status: str | None = Field(
        default=None,
        description="Only after create or update: 'ok', or why DIGARTA may not contact the URL "
        "now (target_blocked, https_required, unresolvable). The instance is saved either way.",
    )

    @classmethod
    def of(
        cls, instance: PaperlessInstance, connections: int, target_status: str | None = None
    ) -> AdminInstanceInfo:
        return cls(
            id=instance.id,
            name=instance.name,
            base_url=instance.base_url,
            connections=connections,
            created_at=instance.created_at,
            updated_at=instance.updated_at,
            target_status=target_status,
        )


def _instance_error(exc: instances.InstanceError) -> HTTPException:
    code = status.HTTP_409_CONFLICT if exc.reason == "name_taken" else 422
    return HTTPException(code, exc.reason)


@admin_router.get("", response_model=list[AdminInstanceInfo])
async def list_instances(_: AdminPrincipal, db: DbSession) -> list[AdminInstanceInfo]:
    return [AdminInstanceInfo.of(i, count) for i, count in await instances.list_instances(db)]


@admin_router.post(
    "",
    response_model=AdminInstanceInfo,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "name_taken"}, 422: {"description": "invalid_url"}},
)
async def create_instance(
    body: CreateInstanceRequest, principal: AdminPrincipal, db: DbSession, client: Client
) -> AdminInstanceInfo:
    try:
        instance = await instances.create_instance(
            db, principal, name=body.name, base_url=body.base_url
        )
    except instances.InstanceError as exc:
        raise _instance_error(exc) from None
    hint = await instances.target_status(instance.base_url, client.allowlist, client.resolver)
    return AdminInstanceInfo.of(instance, 0, hint)


@admin_router.patch(
    "/{instance_id}",
    response_model=AdminInstanceInfo,
    responses={
        404: {"description": "Unknown instance"},
        409: {"description": "name_taken"},
        422: {"description": "invalid_url"},
    },
)
async def update_instance(
    instance_id: uuid.UUID,
    body: UpdateInstanceRequest,
    principal: AdminPrincipal,
    db: DbSession,
    client: Client,
) -> AdminInstanceInfo:
    try:
        instance = await instances.update_instance(
            db, principal, instance_id, name=body.name, base_url=body.base_url
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found") from None
    except instances.InstanceError as exc:
        raise _instance_error(exc) from None
    counts = dict((i.id, count) for i, count in await instances.list_instances(db))
    hint = await instances.target_status(instance.base_url, client.allowlist, client.resolver)
    return AdminInstanceInfo.of(instance, counts.get(instance.id, 0), hint)


@admin_router.delete(
    "/{instance_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "Unknown instance"}},
)
async def delete_instance(instance_id: uuid.UUID, principal: AdminPrincipal, db: DbSession) -> None:
    try:
        await instances.delete_instance(db, principal, instance_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found") from None


class DefaultTagInfo(BaseModel):
    """A tag every export to this instance gets (0.7.0, ADR-0020); found or created by name
    with the exporting user's token, right before each export."""

    enabled: bool
    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] = ""


@admin_router.get(
    "/{instance_id}/default-tag",
    response_model=DefaultTagInfo,
    responses={404: {"description": "Unknown instance"}},
)
async def get_default_tag(
    instance_id: uuid.UUID, _: AdminPrincipal, db: DbSession
) -> DefaultTagInfo:
    instance = await db.get(PaperlessInstance, instance_id)
    if instance is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found")
    return DefaultTagInfo(
        enabled=instance.default_tag_enabled, name=instance.default_tag_name or ""
    )


@admin_router.put(
    "/{instance_id}/default-tag",
    response_model=DefaultTagInfo,
    responses={
        404: {"description": "Unknown instance"},
        422: {"description": "name_required: enabled without a name"},
    },
)
async def set_default_tag(
    instance_id: uuid.UUID, body: DefaultTagInfo, principal: AdminPrincipal, db: DbSession
) -> DefaultTagInfo:
    """Turn the default tag on or off and set its name (nothing is created here)."""
    instance = await db.get(PaperlessInstance, instance_id)
    if instance is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found")
    name = clean_name(body.name)
    if body.enabled and not name:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "name_required")
    instance.default_tag_enabled = body.enabled
    instance.default_tag_name = name or None
    await record_event(
        db,
        action="paperless_instance.default_tag",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_instance",
        object_id=str(instance.id),
        details={"updated": body.enabled},
    )
    await db.commit()
    return DefaultTagInfo(
        enabled=instance.default_tag_enabled, name=instance.default_tag_name or ""
    )


# --- Users: own connections -----------------------------------------------------------------


class SaveConnectionRequest(BaseModel):
    token: SecretStr = Field(
        min_length=1,
        max_length=MAX_TOKEN_LENGTH,
        description="Paperless-ngx API token of your own Paperless user. Never returned.",
    )


class MetadataCounts(BaseModel):
    correspondents: int
    document_types: int
    tags: int
    custom_fields: int


class MetadataStatus(BaseModel):
    refreshed_at: datetime | None = Field(description="Last successful refresh")
    error: str | None = Field(description="Error code of the last refresh, null if it worked")
    refreshing: bool = Field(description="A refresh is waiting or running")
    counts: MetadataCounts

    @classmethod
    def of(cls, connection: PaperlessConnection, counts: dict[MetadataKind, int]) -> MetadataStatus:
        return cls(
            refreshed_at=connection.metadata_refreshed_at,
            error=connection.metadata_error,
            refreshing=cache.is_refreshing(connection),
            counts=MetadataCounts(
                correspondents=counts[MetadataKind.CORRESPONDENT],
                document_types=counts[MetadataKind.DOCUMENT_TYPE],
                tags=counts[MetadataKind.TAG],
                custom_fields=counts[MetadataKind.CUSTOM_FIELD],
            ),
        )


class ConnectionInfo(BaseModel):
    paperless_username: str | None
    paperless_version: str | None
    checked_at: datetime | None
    last_error: str | None = Field(description="Error code of the last check, null if it worked")
    updated_at: datetime
    metadata: MetadataStatus

    @classmethod
    def of(cls, connection: PaperlessConnection, counts: dict[MetadataKind, int]) -> ConnectionInfo:
        return cls(
            paperless_username=connection.paperless_username,
            paperless_version=connection.paperless_version,
            checked_at=connection.checked_at,
            last_error=connection.last_error,
            updated_at=connection.updated_at,
            metadata=MetadataStatus.of(connection, counts),
        )

    @classmethod
    async def load(cls, db: AsyncSession, connection: PaperlessConnection) -> ConnectionInfo:
        counts = await cache.counts(db, [connection.id])
        return cls.of(connection, counts[connection.id])


class UserInstanceInfo(BaseModel):
    id: uuid.UUID
    name: str
    base_url: str
    connection: ConnectionInfo | None


class PaperlessOverview(BaseModel):
    encryption_available: bool = Field(
        description="False if the server has no key file; tokens cannot be saved then"
    )
    instances: list[UserInstanceInfo]


_CONNECTION_ERRORS: dict[int | str, dict[str, str]] = {
    404: {"description": "Unknown instance or no connection"},
    429: {"description": "Too many checks"},
    503: {"description": "encryption_unavailable: the server has no key file"},
}


def _require_box(box: SecretBox | None) -> SecretBox:
    if box is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "encryption_unavailable")
    return box


def _context(
    box: SecretBox | None, client: OutboundClient, settings: Settings, now: datetime
) -> connections.ConnectionContext:
    return connections.ConnectionContext(
        box=_require_box(box), client=client, settings=settings, now=now
    )


def _throttled(exc: ThrottledError) -> HTTPException:
    return HTTPException(
        status.HTTP_429_TOO_MANY_REQUESTS,
        "too many checks",
        headers={"Retry-After": str(exc.retry_after_seconds)},
    )


@router.get("/instances", response_model=PaperlessOverview)
async def overview(principal: CurrentPrincipal, db: DbSession, box: Box) -> PaperlessOverview:
    rows = await connections.list_for_user(db, principal.user_id)
    counts = await cache.counts(db, [c.id for _, c in rows if c is not None])
    return PaperlessOverview(
        encryption_available=box is not None,
        instances=[
            UserInstanceInfo(
                id=instance.id,
                name=instance.name,
                base_url=instance.base_url,
                connection=ConnectionInfo.of(connection, counts[connection.id])
                if connection
                else None,
            )
            for instance, connection in rows
        ],
    )


@router.put(
    "/instances/{instance_id}/connection",
    response_model=ConnectionInfo,
    responses={
        **_CONNECTION_ERRORS,
        409: {"description": "token_rejected, unsupported_version, target_blocked, ..."},
        422: {"description": "Malformed token"},
        502: {"description": "unresolvable, unreachable, timeout, tls_error, invalid_response"},
    },
)
async def save_connection(
    instance_id: uuid.UUID,
    body: SaveConnectionRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
    box: Box,
    client: Client,
) -> ConnectionInfo:
    token = body.token.get_secret_value().strip()
    if not TOKEN_PATTERN.fullmatch(token):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_token_format")
    context = _context(box, client, settings, now)
    try:
        connection = await connections.save_connection(db, principal, instance_id, token, context)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "instance not found") from None
    except ThrottledError as exc:
        raise _throttled(exc) from None
    except PaperlessError as exc:
        code = status.HTTP_409_CONFLICT if exc.code in _CONFLICT_CODES else 502
        raise HTTPException(code, exc.code) from None
    return await ConnectionInfo.load(db, connection)


@router.post(
    "/instances/{instance_id}/connection/check",
    response_model=ConnectionInfo,
    responses=_CONNECTION_ERRORS,
)
async def check_connection(
    instance_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
    box: Box,
    client: Client,
) -> ConnectionInfo:
    """Check the stored token again. The result is in ``last_error`` (200 either way)."""
    context = _context(box, client, settings, now)
    try:
        connection = await connections.check_connection(db, principal, instance_id, context)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found") from None
    except ThrottledError as exc:
        raise _throttled(exc) from None
    return await ConnectionInfo.load(db, connection)


@router.delete(
    "/instances/{instance_id}/connection",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "No connection"}},
)
async def delete_connection(
    instance_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> None:
    try:
        await connections.delete_connection(db, principal, instance_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found") from None


# --- Users: metadata cache (#27) --------------------------------------------------------------


class NamedItem(BaseModel):
    id: int
    name: str


class TagItem(NamedItem):
    color: str | None
    is_inbox_tag: bool
    parent: int | None


class SelectOption(BaseModel):
    id: str
    label: str


class CustomFieldItem(NamedItem):
    data_type: str
    select_options: list[SelectOption]


class PaperlessMetadataView(BaseModel):
    """What the user's token may see in Paperless-ngx, as of ``status.refreshed_at``."""

    status: MetadataStatus
    correspondents: list[NamedItem]
    document_types: list[NamedItem]
    tags: list[TagItem]
    custom_fields: list[CustomFieldItem]
    task_field: int | None = Field(
        default=None,
        description="The custom field that marks a document as a task (0.6.0), if it is visible",
    )


def _details(item: PaperlessMetadata) -> dict[str, object]:
    return {"id": item.paperless_id, "name": item.name, **item.details}


@router.get(
    "/instances/{instance_id}/metadata",
    response_model=PaperlessMetadataView,
    responses={404: {"description": "No connection to this instance"}},
)
async def metadata(
    instance_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession
) -> PaperlessMetadataView:
    try:
        view = await cache.load(db, principal.user_id, instance_id)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found") from None
    task = await tasklist.task_field(db, instance_id)
    by_kind: dict[MetadataKind, list[dict[str, object]]] = {kind: [] for kind in MetadataKind}
    for item in view.items:
        by_kind[MetadataKind(item.kind)].append(_details(item))
    return PaperlessMetadataView(
        status=MetadataStatus.of(
            view.connection, {kind: len(items) for kind, items in by_kind.items()}
        ),
        correspondents=[NamedItem.model_validate(i) for i in by_kind[MetadataKind.CORRESPONDENT]],
        document_types=[NamedItem.model_validate(i) for i in by_kind[MetadataKind.DOCUMENT_TYPE]],
        tags=[TagItem.model_validate(i) for i in by_kind[MetadataKind.TAG]],
        custom_fields=[
            CustomFieldItem.model_validate({"select_options": [], **i})
            for i in by_kind[MetadataKind.CUSTOM_FIELD]
        ],
        task_field=task if task in {i["id"] for i in by_kind[MetadataKind.CUSTOM_FIELD]} else None,
    )


@router.post(
    "/instances/{instance_id}/metadata/refresh",
    response_model=ConnectionInfo,
    status_code=status.HTTP_202_ACCEPTED,
    responses=_CONNECTION_ERRORS,
)
async def refresh_metadata(
    instance_id: uuid.UUID,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
    box: Box,
) -> ConnectionInfo:
    """Fetch the metadata again in the background; poll the overview for the result."""
    _require_box(box)
    try:
        connection = await cache.request_manual_refresh(
            db, principal.user_id, instance_id, now=now, settings=settings
        )
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "connection not found") from None
    except ThrottledError as exc:
        raise _throttled(exc) from None
    return await ConnectionInfo.load(db, connection)
