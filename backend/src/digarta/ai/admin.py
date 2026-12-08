"""Admin management of AI providers and models (ADR-0008, #30, #31).

API keys are encrypted with the master key (ADR-0005), bound to their provider row, never
returned and never logged. A provider whose URL resolves to a public address is always
external, whatever the admin chose: document text would leave the house.
"""

import ipaddress
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai import privacy
from digarta.ai.adapters import OllamaProvider, OpenAICompatibleProvider
from digarta.ai.models import AIModel, AIProviderRecord, SystemSettings
from digarta.ai.provider import AIProvider, DiscoveredModel, ProviderKind
from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import (
    OutboundError,
    OutboundErrorCode,
    check_target,
    is_public,
)
from digarta.paperless.instances import InstanceError, normalise_base_url


class AdminError(Exception):
    """``reason``: name_taken, model_exists, invalid_url, invalid_limits,
    encryption_unavailable, key_unreadable."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def associated_data(provider_id: uuid.UUID) -> bytes:
    return f"digarta:ai_provider:{provider_id}".encode()


def provider_for(
    record: AIProviderRecord, box: SecretBox | None, client: OutboundClient
) -> AIProvider:
    """The adapter for a stored provider, with its decrypted key."""
    api_key: str | None = None
    if record.api_key_ciphertext is not None:
        if box is None:
            raise AdminError("encryption_unavailable")
        try:
            api_key = box.decrypt(
                record.api_key_ciphertext, record.key_id or "", associated_data(record.id)
            )
        except DecryptionError:
            raise AdminError("key_unreadable") from None
    adapter = OllamaProvider if record.kind == ProviderKind.OLLAMA else OpenAICompatibleProvider
    return adapter(client=client, base_url=record.base_url, api_key=api_key)


async def target_status(base_url: str, client: OutboundClient) -> tuple[str, bool]:
    """``ok`` or why DIGARTA cannot reach the URL now, and whether it is a public address."""
    try:
        target = await check_target(base_url, client.allowlist, client.resolver)
    except OutboundError as exc:
        return exc.code.value, exc.code is OutboundErrorCode.HTTPS_REQUIRED
    return "ok", is_public(ipaddress.ip_address(target.address))


def _url(base_url: str) -> str:
    try:
        return normalise_base_url(base_url)
    except InstanceError:
        raise AdminError("invalid_url") from None


async def _commit(db: AsyncSession, conflict: str) -> None:
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "uq_ai_providers_name" in str(exc.orig) or "uq_ai_models_provider_id" in str(exc.orig):
            raise AdminError(conflict) from None
        raise


async def _audit(
    db: AsyncSession, principal: Principal, action: str, object_type: str, object_id: uuid.UUID
) -> None:
    await record_event(
        db,
        action=action,
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type=object_type,
        object_id=str(object_id),
    )


def _set_key(record: AIProviderRecord, api_key: str | None, box: SecretBox | None) -> None:
    if api_key is None:
        record.api_key_ciphertext = None
        record.key_id = None
        return
    if box is None:
        raise AdminError("encryption_unavailable")
    record.api_key_ciphertext = box.encrypt(api_key, associated_data(record.id))
    record.key_id = box.key_id


@dataclass(frozen=True)
class SavedProvider:
    record: AIProviderRecord
    target_status: str


async def create_provider(
    db: AsyncSession,
    principal: Principal,
    *,
    name: str,
    kind: ProviderKind,
    base_url: str,
    external: bool,
    api_key: str | None,
    box: SecretBox | None,
    client: OutboundClient,
) -> SavedProvider:
    url = _url(base_url)
    status, public = await target_status(url, client)
    record = AIProviderRecord(
        id=uuid.uuid7(),
        name=name,
        kind=kind.value,
        base_url=url,
        external=external or public,
        enabled=True,
    )
    _set_key(record, api_key, box)
    db.add(record)
    await _audit(db, principal, "ai_provider.create", "ai_provider", record.id)
    await _commit(db, "name_taken")
    return SavedProvider(record, status)


async def get_provider(db: AsyncSession, provider_id: uuid.UUID) -> AIProviderRecord:
    record = await db.get(AIProviderRecord, provider_id)
    if record is None:
        raise ObjectNotFoundError
    return record


async def update_provider(
    db: AsyncSession,
    principal: Principal,
    provider_id: uuid.UUID,
    *,
    name: str | None = None,
    base_url: str | None = None,
    external: bool | None = None,
    enabled: bool | None = None,
    api_key: str | None = None,
    clear_api_key: bool = False,
    box: SecretBox | None,
    client: OutboundClient,
) -> SavedProvider:
    record = await get_provider(db, provider_id)
    if name is not None:
        record.name = name
    if base_url is not None:
        record.base_url = _url(base_url)
    if enabled is not None:
        record.enabled = enabled
    status, public = await target_status(record.base_url, client)
    record.external = (record.external if external is None else external) or public
    if clear_api_key:
        _set_key(record, None, box)
    elif api_key is not None:
        _set_key(record, api_key, box)
    await _audit(db, principal, "ai_provider.update", "ai_provider", record.id)
    await _commit(db, "name_taken")
    await db.refresh(record)
    return SavedProvider(record, status)


async def delete_provider(db: AsyncSession, principal: Principal, provider_id: uuid.UUID) -> None:
    record = await get_provider(db, provider_id)
    await db.delete(record)
    await _audit(db, principal, "ai_provider.delete", "ai_provider", provider_id)
    await db.commit()


async def discover(
    db: AsyncSession, provider_id: uuid.UUID, *, box: SecretBox | None, client: OutboundClient
) -> list[DiscoveredModel]:
    """Ask the provider which models it offers. Raises ``AIError`` on provider problems."""
    record = await get_provider(db, provider_id)
    return await provider_for(record, box, client).list_models()


async def list_providers(db: AsyncSession) -> list[tuple[AIProviderRecord, list[AIModel]]]:
    providers = list(await db.scalars(select(AIProviderRecord).order_by(AIProviderRecord.name)))
    models = list(await db.scalars(select(AIModel).order_by(AIModel.display_name, AIModel.name)))
    return [(p, [m for m in models if m.provider_id == p.id]) for p in providers]


@dataclass(frozen=True)
class ModelSettings:
    display_name: str | None = None
    enabled: bool | None = None
    structured_output: str | None = None
    context_tokens: int | None = None
    max_output_tokens: int | None = None
    timeout_seconds: int | None = None
    privacy_class: int | None = None  # 1-3; unchanged when None
    unclassify: bool = False  # back to "not classified" (no document data)
    text_enabled: bool | None = None  # suggestions and chat (0.8.0)
    ocr_enabled: bool | None = None  # text recognition from page images (0.8.0)


def _check_limits(model: AIModel) -> None:
    if model.max_output_tokens >= model.context_tokens:
        raise AdminError("invalid_limits")


async def add_model(
    db: AsyncSession,
    principal: Principal,
    provider_id: uuid.UUID,
    name: str,
    settings: ModelSettings,
) -> AIModel:
    await get_provider(db, provider_id)
    model = AIModel(
        id=uuid.uuid7(),
        provider_id=provider_id,
        name=name,
        display_name=settings.display_name or name[:100],
        enabled=True if settings.enabled is None else settings.enabled,
        structured_output=settings.structured_output or "json_schema",
        context_tokens=settings.context_tokens or 8192,
        max_output_tokens=settings.max_output_tokens or 1024,
        timeout_seconds=settings.timeout_seconds or 120,
        privacy_class=settings.privacy_class,  # unclassified unless the admin chose one
        text_enabled=True if settings.text_enabled is None else settings.text_enabled,
        ocr_enabled=bool(settings.ocr_enabled),
    )
    _check_limits(model)
    db.add(model)
    await _audit(db, principal, "ai_model.create", "ai_model", model.id)
    await _commit(db, "model_exists")
    return model


async def _model(db: AsyncSession, provider_id: uuid.UUID, model_id: uuid.UUID) -> AIModel:
    model = await db.get(AIModel, model_id)
    if model is None or model.provider_id != provider_id:
        raise ObjectNotFoundError
    return model


async def update_model(
    db: AsyncSession,
    principal: Principal,
    provider_id: uuid.UUID,
    model_id: uuid.UUID,
    settings: ModelSettings,
) -> AIModel:
    model = await _model(db, provider_id, model_id)
    for field_name in (
        "display_name",
        "enabled",
        "structured_output",
        "context_tokens",
        "max_output_tokens",
        "timeout_seconds",
        "text_enabled",
        "ocr_enabled",
    ):
        value = getattr(settings, field_name)
        if value is not None:
            setattr(model, field_name, value)
    _check_limits(model)
    await _audit(db, principal, "ai_model.update", "ai_model", model.id)
    new_class = None if settings.unclassify else settings.privacy_class or model.privacy_class
    if new_class != model.privacy_class:
        # Takes effect for the next transfer; every transfer is checked right before (ADR-0014).
        await record_event(
            db,
            action="ai_model.privacy_class",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="ai_model",
            object_id=str(model.id),
            details={"privacy_class": new_class, "previous_class": model.privacy_class},
        )
        model.privacy_class = new_class
    await db.commit()
    await db.refresh(model)
    return model


async def delete_model(
    db: AsyncSession, principal: Principal, provider_id: uuid.UUID, model_id: uuid.UUID
) -> None:
    model = await _model(db, provider_id, model_id)
    await db.delete(model)
    await _audit(db, principal, "ai_model.delete", "ai_model", model_id)
    await db.commit()


async def system_settings(db: AsyncSession) -> SystemSettings:
    return await db.get_one(SystemSettings, 1)


async def default_document_class(db: AsyncSession) -> int:
    """Privacy class of new uploads (0.5.0): the admin's choice, class 1 if unset or invalid."""
    value = await db.scalar(select(SystemSettings.default_document_class))
    return int(privacy.parse(value) or privacy.DEFAULT_DOCUMENT_CLASS)


async def external_enabled(db: AsyncSession) -> bool:
    """False while the admin's kill switch blocks every external provider (FR-32)."""
    return bool(await db.scalar(select(SystemSettings.external_ai_enabled)))


async def set_default_document_class(
    db: AsyncSession, principal: Principal, value: int, *, now: datetime
) -> SystemSettings:
    """Privacy class of new uploads; existing documents keep theirs."""
    settings = await system_settings(db)
    if settings.default_document_class != value:
        await record_event(
            db,
            action="ai.default_class.update",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="system_settings",
            object_id="1",
            details={"privacy_class": value, "previous_class": settings.default_document_class},
        )
        settings.default_document_class = value
        settings.updated_at, settings.updated_by = now, principal.user_id
        await db.commit()
    return settings


async def set_external_enabled(
    db: AsyncSession, principal: Principal, enabled: bool, *, now: datetime
) -> SystemSettings:
    settings = await system_settings(db)
    if settings.external_ai_enabled != enabled:
        settings.external_ai_enabled = enabled
        settings.updated_at = now
        settings.updated_by = principal.user_id
        await record_event(
            db,
            action="ai.external.enable" if enabled else "ai.external.disable",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="system_settings",
            object_id="1",
        )
        await db.commit()
    return settings


def usable(model: AIModel, provider: AIProviderRecord, external_allowed: bool) -> bool:
    """May this model receive document text now? Checked when starting and before sending."""
    return model.enabled and provider.enabled and (external_allowed or not provider.external)


async def available_models(
    db: AsyncSession, *, text: bool = True
) -> Sequence[tuple[AIModel, AIProviderRecord]]:
    """Models every user may choose now (FR-30, #30): enabled, of an enabled provider, and
    not external while the kill switch is on (FR-32). ``text``: only models used for
    suggestions and chat (0.8.0; OCR-only models are left out)."""
    allowed = await external_enabled(db)
    rows = await db.execute(
        select(AIModel, AIProviderRecord)
        .join(AIProviderRecord)
        .order_by(func.lower(AIModel.display_name), AIModel.id)
    )
    return [(m, p) for m, p in rows.all() if usable(m, p, allowed) and (m.text_enabled or not text)]


# The synthetic image of the OCR connection test (0.8.0): no user data ever.
OCR_TEST_NUMBER: Final = "4711"


def _ocr_test_image() -> bytes:
    import io

    from PIL import Image, ImageDraw

    image = Image.new("RGB", (900, 300), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 60), "DIGARTA OCR TEST", fill="black", font_size=48)
    draw.text((40, 160), f"Nr. {OCR_TEST_NUMBER}", fill="black", font_size=64)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


async def test_ocr(
    db: AsyncSession,
    provider_id: uuid.UUID,
    model_id: uuid.UUID,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> tuple[bool, str]:
    """Whether the model reads a synthetic test image; raises AIError on provider errors."""
    from digarta.ai.provider import OcrRequest

    model = await _model(db, provider_id, model_id)
    record = await db.get_one(AIProviderRecord, provider_id)
    provider = provider_for(record, box, client)
    text = await provider.recognize_text(
        OcrRequest(
            model=model.name,
            image_png=_ocr_test_image(),
            max_output_tokens=min(model.max_output_tokens, 256),
            timeout_seconds=model.timeout_seconds,
        )
    )
    return OCR_TEST_NUMBER in text, " ".join(text.split())
