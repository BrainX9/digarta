"""AI providers and models (ADR-0008, #30, #31).

Admins manage providers (with one encrypted, write-only API key each) and their models; every
user may list the enabled models. Session with CSRF only; API keys are not accepted.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Self

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field, SecretStr, StringConstraints, model_validator
from sqlalchemy import select

from digarta.ai import admin, privacy
from digarta.ai.models import AIModel, AIProviderRecord, SystemSettings
from digarta.ai.provider import AIError, AIErrorCode, ProviderKind, StructuredOutput
from digarta.api.v1.paperless import Box, Client
from digarta.auth.dependencies import AdminPrincipal, AppSettings, CurrentPrincipal, DbSession, Now
from digarta.auth.permissions import ObjectNotFoundError
from digarta.core.throttle import ThrottledError
from digarta.ingestion.models import Document
from digarta.paperless.connections import count_check

admin_router = APIRouter(prefix="/api/v1/admin/ai-providers", tags=["admin"])
router = APIRouter(prefix="/api/v1/ai", tags=["ai"])

# 1 green (strict), 2 orange, 3 red (0.5.0, ADR-0014).
PrivacyClassValue = privacy.PrivacyClass

Name = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
ModelName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
DisplayName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$"
    ),
]
BaseUrl = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
# 0.8.0: long provider tokens (e.g. about 800 characters) fit; longer input is rejected, never cut.
MAX_API_KEY_LENGTH = 4096
ApiKey = Annotated[SecretStr, Field(min_length=1, max_length=MAX_API_KEY_LENGTH)]
ContextTokens = Annotated[int, Field(ge=512, le=2_000_000)]
OutputTokens = Annotated[int, Field(ge=16, le=65_536)]
TimeoutSeconds = Annotated[int, Field(ge=5, le=600)]

# Problems the admin can fix answer 409; network problems answer 502.
_CONFLICTS = frozenset(
    {
        AIErrorCode.TARGET_BLOCKED,
        AIErrorCode.HTTPS_REQUIRED,
        AIErrorCode.KEY_REJECTED,
        AIErrorCode.MODEL_NOT_FOUND,
        AIErrorCode.REJECTED,
    }
)


class ModelInfo(BaseModel):
    id: uuid.UUID
    name: str
    display_name: str
    enabled: bool
    structured_output: StructuredOutput
    context_tokens: int
    max_output_tokens: int
    timeout_seconds: int
    privacy_class: PrivacyClassValue | None = Field(
        description="1 green (strict) to 3 red; null = not classified: no document data"
    )
    text_enabled: bool = Field(default=True, description="Used for suggestions and chat")
    ocr_enabled: bool = Field(default=False, description="Used for text recognition (0.8.0)")

    @classmethod
    def of(cls, model: AIModel) -> ModelInfo:
        return cls(
            id=model.id,
            name=model.name,
            display_name=model.display_name,
            enabled=model.enabled,
            structured_output=StructuredOutput(model.structured_output),
            context_tokens=model.context_tokens,
            max_output_tokens=model.max_output_tokens,
            timeout_seconds=model.timeout_seconds,
            privacy_class=privacy.parse(model.privacy_class),
            text_enabled=model.text_enabled,
            ocr_enabled=model.ocr_enabled,
        )


class ProviderInfo(BaseModel):
    id: uuid.UUID
    name: str
    kind: ProviderKind
    base_url: str
    external: bool = Field(description="Document text leaves the house; forced for public URLs")
    enabled: bool
    has_api_key: bool
    models: list[ModelInfo]
    created_at: datetime
    updated_at: datetime
    target_status: str | None = Field(
        default=None,
        description="Only after create or update: 'ok', or why DIGARTA cannot reach the URL now",
    )

    @classmethod
    def of(
        cls, record: AIProviderRecord, models: list[AIModel], target_status: str | None = None
    ) -> ProviderInfo:
        return cls(
            id=record.id,
            name=record.name,
            kind=ProviderKind(record.kind),
            base_url=record.base_url,
            external=record.external,
            enabled=record.enabled,
            has_api_key=record.api_key_ciphertext is not None,
            models=[ModelInfo.of(m) for m in models],
            created_at=record.created_at,
            updated_at=record.updated_at,
            target_status=target_status,
        )


class CreateProviderRequest(BaseModel):
    name: Name
    kind: ProviderKind
    base_url: BaseUrl = Field(description="OpenAI-compatible: ends in /v1; Ollama: server URL")
    external: bool = True
    api_key: ApiKey | None = None


class UpdateProviderRequest(BaseModel):
    name: Name | None = None
    base_url: BaseUrl | None = None
    external: bool | None = None
    enabled: bool | None = None
    api_key: ApiKey | None = None
    clear_api_key: bool = False


class ModelRequest(BaseModel):
    display_name: DisplayName | None = None
    enabled: bool | None = None
    structured_output: StructuredOutput | None = None
    context_tokens: ContextTokens | None = None
    max_output_tokens: OutputTokens | None = None
    timeout_seconds: TimeoutSeconds | None = None
    privacy_class: PrivacyClassValue | None = Field(
        default=None, description="Confirmed by the admin for exactly this connection"
    )
    unclassify: bool | None = Field(default=None, description="true: back to 'not classified'")
    text_enabled: bool | None = Field(default=None, description="Suggestions and chat")
    ocr_enabled: bool | None = Field(
        default=None, description="Text recognition from page images (needs image input)"
    )

    def settings(self) -> admin.ModelSettings:
        return admin.ModelSettings(
            display_name=self.display_name,
            enabled=self.enabled,
            structured_output=self.structured_output.value if self.structured_output else None,
            context_tokens=self.context_tokens,
            max_output_tokens=self.max_output_tokens,
            timeout_seconds=self.timeout_seconds,
            privacy_class=self.privacy_class,
            unclassify=bool(self.unclassify),
            text_enabled=self.text_enabled,
            ocr_enabled=self.ocr_enabled,
        )


class CreateModelRequest(ModelRequest):
    name: ModelName

    @model_validator(mode="after")
    def _output_below_context(self) -> Self:
        if (self.max_output_tokens or 1024) >= (self.context_tokens or 8192):
            msg = "max_output_tokens must be lower than context_tokens"
            raise ValueError(msg)
        return self


class DiscoveredModelInfo(BaseModel):
    name: str
    context_tokens: int | None
    added: bool


class AvailableModel(BaseModel):
    id: uuid.UUID
    display_name: str
    provider_name: str
    external: bool
    privacy_class: PrivacyClassValue | None = Field(
        default=None, description="null = not classified: never receives document data"
    )
    blocked_reason: privacy.Denial | None = Field(
        default=None,
        description="With document_id: why this model may not process that document",
    )


def _admin_error(exc: admin.AdminError) -> HTTPException:
    codes = {
        "invalid_url": 422,
        "invalid_limits": 422,
        "encryption_unavailable": status.HTTP_503_SERVICE_UNAVAILABLE,
    }
    return HTTPException(codes.get(exc.reason, status.HTTP_409_CONFLICT), exc.reason)


_NOT_FOUND = HTTPException(status.HTTP_404_NOT_FOUND, "not found")
_RESPONSES: dict[int | str, dict[str, Any]] = {
    404: {"description": "Unknown provider or model"},
    409: {"description": "name_taken, model_exists, key_unreadable"},
    422: {"description": "invalid_url, invalid_limits"},
    503: {"description": "encryption_unavailable"},
}


async def _info(db: DbSession, record: AIProviderRecord, target: str | None) -> ProviderInfo:
    models = [m for p, ms in await admin.list_providers(db) if p.id == record.id for m in ms]
    return ProviderInfo.of(record, models, target)


@admin_router.get("", response_model=list[ProviderInfo])
async def list_providers(_: AdminPrincipal, db: DbSession) -> list[ProviderInfo]:
    return [ProviderInfo.of(p, models) for p, models in await admin.list_providers(db)]


@admin_router.post(
    "", response_model=ProviderInfo, status_code=status.HTTP_201_CREATED, responses=_RESPONSES
)
async def create_provider(
    body: CreateProviderRequest, principal: AdminPrincipal, db: DbSession, box: Box, client: Client
) -> ProviderInfo:
    try:
        saved = await admin.create_provider(
            db,
            principal,
            name=body.name,
            kind=body.kind,
            base_url=body.base_url,
            external=body.external,
            api_key=body.api_key.get_secret_value() if body.api_key else None,
            box=box,
            client=client,
        )
    except admin.AdminError as exc:
        raise _admin_error(exc) from None
    return ProviderInfo.of(saved.record, [], saved.target_status)


@admin_router.patch("/{provider_id}", response_model=ProviderInfo, responses=_RESPONSES)
async def update_provider(
    provider_id: uuid.UUID,
    body: UpdateProviderRequest,
    principal: AdminPrincipal,
    db: DbSession,
    box: Box,
    client: Client,
) -> ProviderInfo:
    try:
        saved = await admin.update_provider(
            db,
            principal,
            provider_id,
            name=body.name,
            base_url=body.base_url,
            external=body.external,
            enabled=body.enabled,
            api_key=body.api_key.get_secret_value() if body.api_key else None,
            clear_api_key=body.clear_api_key,
            box=box,
            client=client,
        )
    except ObjectNotFoundError:
        raise _NOT_FOUND from None
    except admin.AdminError as exc:
        raise _admin_error(exc) from None
    return await _info(db, saved.record, saved.target_status)


@admin_router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT, responses=_RESPONSES)
async def delete_provider(provider_id: uuid.UUID, principal: AdminPrincipal, db: DbSession) -> None:
    try:
        await admin.delete_provider(db, principal, provider_id)
    except ObjectNotFoundError:
        raise _NOT_FOUND from None


@admin_router.post(
    "/{provider_id}/discover",
    response_model=list[DiscoveredModelInfo],
    responses={
        **_RESPONSES,
        429: {"description": "Too many outbound checks"},
        502: {"description": "unreachable, timeout, invalid_response, rate_limited"},
    },
)
async def discover_models(
    provider_id: uuid.UUID,
    principal: AdminPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
    box: Box,
    client: Client,
) -> list[DiscoveredModelInfo]:
    """Ask the provider which models it offers (counts against the outbound check limit)."""
    try:
        await count_check(db, principal.user_id, now=now, settings=settings)
        discovered = await admin.discover(db, provider_id, box=box, client=client)
    except ThrottledError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many checks",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    except ObjectNotFoundError:
        raise _NOT_FOUND from None
    except admin.AdminError as exc:
        raise _admin_error(exc) from None
    except AIError as exc:
        code = status.HTTP_409_CONFLICT if exc.code in _CONFLICTS else 502
        raise HTTPException(code, exc.code.value) from None
    added = {m.name for p, ms in await admin.list_providers(db) if p.id == provider_id for m in ms}
    return [
        DiscoveredModelInfo(name=m.name, context_tokens=m.context_tokens, added=m.name in added)
        for m in discovered
    ]


@admin_router.post(
    "/{provider_id}/models",
    response_model=ModelInfo,
    status_code=status.HTTP_201_CREATED,
    responses=_RESPONSES,
)
async def add_model(
    provider_id: uuid.UUID, body: CreateModelRequest, principal: AdminPrincipal, db: DbSession
) -> ModelInfo:
    try:
        model = await admin.add_model(db, principal, provider_id, body.name, body.settings())
    except ObjectNotFoundError:
        raise _NOT_FOUND from None
    except admin.AdminError as exc:
        raise _admin_error(exc) from None
    return ModelInfo.of(model)


@admin_router.patch(
    "/{provider_id}/models/{model_id}", response_model=ModelInfo, responses=_RESPONSES
)
async def update_model(
    provider_id: uuid.UUID,
    model_id: uuid.UUID,
    body: ModelRequest,
    principal: AdminPrincipal,
    db: DbSession,
) -> ModelInfo:
    try:
        model = await admin.update_model(db, principal, provider_id, model_id, body.settings())
    except ObjectNotFoundError:
        raise _NOT_FOUND from None
    except admin.AdminError as exc:
        raise _admin_error(exc) from None
    return ModelInfo.of(model)


@admin_router.delete(
    "/{provider_id}/models/{model_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_RESPONSES,
)
async def delete_model(
    provider_id: uuid.UUID, model_id: uuid.UUID, principal: AdminPrincipal, db: DbSession
) -> None:
    try:
        await admin.delete_model(db, principal, provider_id, model_id)
    except ObjectNotFoundError:
        raise _NOT_FOUND from None


class OcrTestResult(BaseModel):
    ok: bool = Field(description="The model read the test number from a synthetic image")
    text: str = Field(description="What the model recognised (first 200 characters)")


@admin_router.post(
    "/{provider_id}/models/{model_id}/ocr-test",
    response_model=OcrTestResult,
    responses={
        **_RESPONSES,
        429: {"description": "Too many outbound checks"},
        502: {"description": "unreachable, timeout, invalid_response, rate_limited"},
    },
)
async def test_ocr_model(
    provider_id: uuid.UUID,
    model_id: uuid.UUID,
    principal: AdminPrincipal,
    db: DbSession,
    settings: AppSettings,
    now: Now,
    box: Box,
    client: Client,
) -> OcrTestResult:
    """Send a synthetic image with a known number (never a user's document) and check that
    the model reads it (0.8.0). Counts against the outbound check limit."""
    try:
        await count_check(db, principal.user_id, now=now, settings=settings)
        ok, text = await admin.test_ocr(db, provider_id, model_id, box=box, client=client)
    except ThrottledError as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many checks",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from None
    except ObjectNotFoundError:
        raise _NOT_FOUND from None
    except admin.AdminError as exc:
        raise _admin_error(exc) from None
    except AIError as exc:
        code = status.HTTP_409_CONFLICT if exc.code in _CONFLICTS else 502
        raise HTTPException(code, exc.code.value) from None
    return OcrTestResult(ok=ok, text=text[:200])


@router.get(
    "/ocr-models",
    response_model=list[AvailableModel],
    responses={404: {"description": "document_id is unknown or not the user's"}},
)
async def available_ocr_models(
    principal: CurrentPrincipal, db: DbSession, document_id: uuid.UUID | None = None
) -> list[AvailableModel]:
    """OCR models every user may choose (0.8.0); with ``document_id`` each says whether the
    privacy policy lets it receive that document's page images."""
    from digarta.documents import ocr

    document_class: int | None = None
    if document_id is not None:
        document = await db.scalar(
            select(Document).where(
                Document.id == document_id, Document.owner_id == principal.user_id
            )
        )
        if document is None:
            raise _NOT_FOUND
        document_class = document.privacy_class
    return [
        AvailableModel(
            id=model.id,
            display_name=model.display_name,
            provider_name=provider.name,
            external=provider.external,
            privacy_class=privacy.parse(model.privacy_class),
            blocked_reason=privacy.decide(model.privacy_class, document_class)
            if document_id is not None
            else None,
        )
        for model, provider in await ocr.ocr_models(db)
    ]


@router.get(
    "/models",
    response_model=list[AvailableModel],
    responses={404: {"description": "document_id is unknown or not the user's"}},
)
async def available_models(
    principal: CurrentPrincipal, db: DbSession, document_id: uuid.UUID | None = None
) -> list[AvailableModel]:
    """The models every user may choose: enabled models of enabled providers (FR-30).

    With ``document_id`` each model says whether the privacy policy lets it process that
    document (ADR-0014). Only a hint for the UI: every transfer is checked again on the server.
    """
    document_class: int | None = None
    if document_id is not None:
        document = await db.scalar(
            select(Document).where(
                Document.id == document_id, Document.owner_id == principal.user_id
            )
        )
        if document is None:
            raise _NOT_FOUND
        document_class = document.privacy_class
    return [
        AvailableModel(
            id=model.id,
            display_name=model.display_name,
            provider_name=provider.name,
            external=provider.external,
            privacy_class=privacy.parse(model.privacy_class),
            blocked_reason=privacy.decide(model.privacy_class, document_class)
            if document_id is not None
            else None,
        )
        for model, provider in await admin.available_models(db)
    ]


class AISettings(BaseModel):
    external_enabled: bool = Field(
        description="False: the kill switch blocks every external provider (FR-32)"
    )
    default_document_class: PrivacyClassValue = Field(
        description="Privacy class of new uploads (0.5.0)"
    )
    updated_at: datetime | None = None
    updated_by: uuid.UUID | None = None


settings_router = APIRouter(prefix="/api/v1/admin/settings", tags=["admin"])


@settings_router.get("/ai", response_model=AISettings)
async def get_ai_settings(_: AdminPrincipal, db: DbSession) -> AISettings:
    settings = await admin.system_settings(db)
    return _settings(settings)


def _settings(settings: SystemSettings) -> AISettings:
    return AISettings(
        external_enabled=settings.external_ai_enabled,
        default_document_class=privacy.parse(settings.default_document_class)
        or privacy.DEFAULT_DOCUMENT_CLASS,
        updated_at=settings.updated_at,
        updated_by=settings.updated_by,
    )


class UpdateAISettings(BaseModel):
    external_enabled: bool | None = None
    default_document_class: PrivacyClassValue | None = None


@settings_router.put("/ai", response_model=AISettings)
async def update_ai_settings(
    body: UpdateAISettings, principal: AdminPrincipal, db: DbSession, now: Now
) -> AISettings:
    """Kill switch (takes effect at once, also for waiting suggestions) and the privacy class
    of new uploads."""
    settings = await admin.system_settings(db)
    if body.external_enabled is not None:
        settings = await admin.set_external_enabled(db, principal, body.external_enabled, now=now)
    if body.default_document_class is not None:
        settings = await admin.set_default_document_class(
            db, principal, int(body.default_document_class), now=now
        )
    return _settings(settings)
