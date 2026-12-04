"""Personal API key management (FR-05). Web session with CSRF only; keys cannot manage keys."""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, StringConstraints

from digarta.auth import api_keys
from digarta.auth.dependencies import AppSettings, CurrentPrincipal, DbSession, Now
from digarta.auth.models import ApiKey
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Scope

router = APIRouter(prefix="/api/v1/api-keys", tags=["api-keys"])

KeyName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]


class ApiKeyStatus(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class CreateApiKeyRequest(BaseModel):
    name: KeyName
    # null: the key does not expire.
    expires_in_days: Literal[30, 90, 365] | None = 365
    scopes: list[Scope] = Field(
        default=[Scope.UPLOAD],
        min_length=1,
        max_length=len(Scope),
        description="upload (send documents) and/or delete (delete own documents)",
    )


class ApiKeyInfo(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str = Field(description="Public part of the key, shown to recognise it")
    scopes: list[Scope]
    status: ApiKeyStatus
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None

    @classmethod
    def of(cls, record: ApiKey, now: datetime) -> ApiKeyInfo:
        if record.revoked_at is not None:
            key_status = ApiKeyStatus.REVOKED
        elif api_keys.is_active(record, now):
            key_status = ApiKeyStatus.ACTIVE
        else:
            key_status = ApiKeyStatus.EXPIRED
        return cls(
            id=record.id,
            name=record.name,
            prefix=record.prefix,
            scopes=[Scope(scope) for scope in record.scopes],
            status=key_status,
            created_at=record.created_at,
            expires_at=record.expires_at,
            last_used_at=record.last_used_at,
            revoked_at=record.revoked_at,
        )


class CreatedApiKey(ApiKeyInfo):
    key: str = Field(description="The full key. Shown only in this response; store it now.")


@router.get("", response_model=list[ApiKeyInfo])
async def list_keys(principal: CurrentPrincipal, db: DbSession, now: Now) -> list[ApiKeyInfo]:
    records = await api_keys.list_api_keys(db, principal.user_id, now=now)
    return [ApiKeyInfo.of(record, now) for record in records]


@router.post(
    "",
    response_model=CreatedApiKey,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "Maximum number of active keys reached"}},
)
async def create_key(
    body: CreateApiKeyRequest,
    principal: CurrentPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
) -> CreatedApiKey:
    try:
        issued = await api_keys.create_api_key(
            db,
            principal,
            name=body.name,
            expires_in_days=body.expires_in_days,
            now=now,
            settings=settings,
            scopes=frozenset(body.scopes),
        )
    except api_keys.ApiKeyLimitError:
        raise HTTPException(status.HTTP_409_CONFLICT, "too many active API keys") from None
    info = ApiKeyInfo.of(issued.record, now)
    return CreatedApiKey(**info.model_dump(), key=issued.key)


@router.delete(
    "/{key_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "Unknown key"}},
)
async def revoke_key(
    key_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession, now: Now
) -> None:
    try:
        await api_keys.revoke_api_key(db, principal, key_id, now=now)
    except ObjectNotFoundError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "API key not found") from None
