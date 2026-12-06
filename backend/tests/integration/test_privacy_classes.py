"""Privacy classes end to end (0.5.0, ADR-0014) against PostgreSQL and a recording fake model.

Every blocked case also asserts that the fake provider received nothing: a UI check alone would
not prove that no data left.
"""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.models import AIModel
from digarta.ai.privacy import PrivacyClass
from digarta.ai.provider import FakeProvider
from digarta.audit.models import AuditEvent
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.documents import chat, classification, suggestions
from digarta.ingestion.models import Document
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_suggestions import _model, _owner, _ready, _run, _start
from tests.integration.test_upload_api import UPLOAD, _client
from tests.pdfs import text_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
ANSWER = {"title": "Rechnung"}


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> AsyncIterator[None]:
    async with engine.begin() as connection:
        for statement in (
            "DELETE FROM procrastinate_jobs",
            "DELETE FROM upload_throttle",
            "DELETE FROM paperless_instances",
            "DELETE FROM ai_providers",
            "UPDATE system_settings SET external_ai_enabled = true, default_document_class = 1",
        ):
            await connection.execute(text(statement))
    yield
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE system_settings SET default_document_class = 1"))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, upload_rate_limit=100)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def admin_web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(admin, "provider_for", lambda *_: provider)
    return provider


async def _classify(factory: Factory, model_id: uuid.UUID, value: int | None) -> None:
    async with factory() as db:
        await db.execute(update(AIModel).where(AIModel.id == model_id).values(privacy_class=value))
        await db.commit()


async def _set_class(factory: Factory, document_id: str, value: int) -> None:
    async with factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(privacy_class=value)
        )
        await db.commit()


async def _reset(factory: Factory, document_id: str) -> None:
    async with factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="READY_FOR_ANALYSIS", failed_stage=None, error_code=None)
        )
        await db.execute(text("DELETE FROM procrastinate_jobs"))
        await db.commit()


async def _actions(factory: Factory, action: str) -> list[dict[str, Any]]:
    async with factory() as db:
        return [
            e.details
            for e in await db.scalars(
                select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)
            )
        ]


@pytest.mark.parametrize("model_class", [1, 2, 3])
@pytest.mark.parametrize("document_class", [1, 2, 3])
async def test_matrix_for_suggestions(
    model_class: int,
    document_class: int,
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    await _classify(session_factory, model_id, model_class)
    await _set_class(session_factory, document_id, document_class)
    started = _start(web, document_id, model_id)
    if model_class <= document_class:
        assert started.status_code == 202, started.text
        fake.answers = [dict(ANSWER)]
        await _run(session_factory, document_id, model_id, instance_id)
        assert len(fake.requests) == 1
    else:
        assert (started.status_code, started.json()["detail"]) == (409, "privacy_class")
        assert fake.requests == []
        assert (await _actions(session_factory, "ai.blocked"))[-1]["reason"] == "privacy_class"


async def test_unclassified_model_and_listing(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    await _classify(session_factory, model_id, None)
    refused = _start(web, document_id, model_id)
    assert refused.json()["detail"] == "model_unclassified"
    assert fake.requests == []

    await _set_class(session_factory, document_id, 2)
    cloud = await _model(session_factory)
    await _classify(session_factory, cloud, 3)
    listed = {
        m["id"]: (m["privacy_class"], m["blocked_reason"])
        for m in web.get(f"/api/v1/ai/models?document_id={document_id}").json()
    }
    assert listed == {
        str(model_id): (None, "model_unclassified"),
        str(cloud): (3, "privacy_class"),
    }
    plain = web.get("/api/v1/ai/models").json()
    assert {m["blocked_reason"] for m in plain} == {None}
    assert web.get(f"/api/v1/ai/models?document_id={uuid.uuid4()}").status_code == 404


async def test_stricter_class_while_waiting_sends_nothing(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    await _set_class(session_factory, document_id, 3)
    model_id = await _model(session_factory)
    await _classify(session_factory, model_id, 3)
    assert _start(web, document_id, model_id).status_code == 202
    # The owner raises the protection after the start, before the worker sends anything.
    await _set_class(session_factory, document_id, 1)
    fake.answers = [dict(ANSWER)]
    await _run(session_factory, document_id, model_id, instance_id)
    assert fake.requests == []
    info = web.get(f"{DOCS}/{document_id}").json()
    assert (info["state"], info["error_code"]) == ("FAILED", "ai_privacy_blocked")

    # The same for a model the admin declassified meanwhile.
    await _reset(session_factory, document_id)
    await _set_class(session_factory, document_id, 3)
    assert _start(web, document_id, model_id).status_code == 202
    await _classify(session_factory, model_id, None)
    await _run(session_factory, document_id, model_id, instance_id)
    assert fake.requests == []
    assert web.get(f"{DOCS}/{document_id}").json()["error_code"] == "ai_privacy_blocked"


async def test_chat_is_checked_at_start_and_before_sending(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    await _classify(session_factory, model_id, 2)
    body = {"model_id": str(model_id), "message": "Wer ist der Korrespondent?"}
    refused = web.post(f"{DOCS}/{document_id}/chat", json=body, headers=_csrf(web))
    assert (refused.status_code, refused.json()["detail"]) == (409, "privacy_class")
    assert fake.requests == []

    # Allowed at the start, but the document becomes stricter before the model is called.
    await _set_class(session_factory, document_id, 2)
    real = suggestions.ai_denial
    calls = 0

    async def raise_in_between(db: AsyncSession, model: uuid.UUID, document: uuid.UUID) -> Any:
        nonlocal calls
        calls += 1
        result = await real(db, model, document)
        if calls == 1:
            await _set_class(session_factory, document_id, 1)
        return result

    monkeypatch.setattr(chat, "ai_denial", raise_in_between)
    streamed = web.post(f"{DOCS}/{document_id}/chat", json=body, headers=_csrf(web))
    assert streamed.status_code == 200
    assert "ai_privacy_blocked" in streamed.text
    assert fake.requests == []
    assert calls == 2


async def test_owner_changes_the_class(
    web: TestClient, admin_web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    url = f"{DOCS}/{document_id}/privacy-class"
    assert web.get(f"{DOCS}/{document_id}").json()["privacy_class"] == 1

    lower = web.put(url, json={"privacy_class": 3}, headers=_csrf(web))
    assert (lower.status_code, lower.json()["detail"]) == (409, "confirmation_required")
    # API keys are not accepted here at all; the service refuses keys for lowering anyway.
    key = _create(web)["key"]
    by_key = web.put(url, json={"privacy_class": 3}, headers={"Authorization": f"Bearer {key}"})
    assert by_key.status_code == 401
    owner = await _owner(session_factory, document_id)
    as_key = Principal(user_id=owner, username="x", role=Role.USER, auth_method="api_key")
    async with session_factory() as db:
        with pytest.raises(classification.ClassificationError) as caught:
            await classification.set_privacy_class(
                db, as_key, uuid.UUID(document_id), PrivacyClass.LOW, confirm_downgrade=True
            )
    assert caught.value.reason == "session_required"
    done = web.put(url, json={"privacy_class": 3, "confirm_downgrade": True}, headers=_csrf(web))
    assert done.json()["privacy_class"] == 3
    # Raising needs no confirmation; the same class again is a no-op.
    raised = web.put(url, json={"privacy_class": 2}, headers=_csrf(web))
    assert raised.json()["privacy_class"] == 2
    assert web.put(url, json={"privacy_class": 2}, headers=_csrf(web)).status_code == 200
    for bad in (0, 4, "x", None):
        assert web.put(url, json={"privacy_class": bad}, headers=_csrf(web)).status_code == 422
    assert web.put(url, json={"privacy_class": 1}).status_code == 403  # CSRF
    assert await _actions(session_factory, "document.privacy_class") == [
        {"privacy_class": 3, "previous_class": 1},
        {"privacy_class": 2, "previous_class": 3},
    ]

    # Nobody else, admins included, can see or change it.
    await _signed_in(admin_web, session_factory, role=Role.ADMIN)
    foreign = admin_web.put(
        url, json={"privacy_class": 3, "confirm_downgrade": True}, headers=_csrf(admin_web)
    )
    assert foreign.status_code == 404


async def test_admin_classifies_models_and_new_uploads(
    web: TestClient, admin_web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(admin_web, session_factory, role=Role.ADMIN)
    provider = admin_web.post(
        "/api/v1/admin/ai-providers",
        json={"name": "Heim", "kind": "ollama", "base_url": "http://llm:11434", "external": False},
        headers=_csrf(admin_web),
    ).json()
    base = f"/api/v1/admin/ai-providers/{provider['id']}/models"
    model = admin_web.post(base, json={"name": "llama"}, headers=_csrf(admin_web)).json()
    assert model["privacy_class"] is None  # a new connection is never classified by itself
    classified = admin_web.patch(
        f"{base}/{model['id']}", json={"privacy_class": 1}, headers=_csrf(admin_web)
    ).json()
    assert classified["privacy_class"] == 1
    again = admin_web.patch(f"{base}/{model['id']}", json={}, headers=_csrf(admin_web)).json()
    assert again["privacy_class"] == 1
    cleared = admin_web.patch(
        f"{base}/{model['id']}", json={"unclassify": True}, headers=_csrf(admin_web)
    ).json()
    assert cleared["privacy_class"] is None
    assert await _actions(session_factory, "ai_model.privacy_class") == [
        {"privacy_class": 1, "previous_class": None},
        {"privacy_class": None, "previous_class": 1},
    ]
    second = admin_web.post(
        base, json={"name": "phi", "privacy_class": 2}, headers=_csrf(admin_web)
    ).json()
    assert second["privacy_class"] == 2

    settings_url = "/api/v1/admin/settings/ai"
    assert admin_web.get(settings_url).json()["default_document_class"] == 1
    changed = admin_web.put(
        settings_url, json={"default_document_class": 3}, headers=_csrf(admin_web)
    ).json()
    assert (changed["default_document_class"], changed["external_enabled"]) == (3, True)
    admin_web.put(settings_url, json={"default_document_class": 3}, headers=_csrf(admin_web))
    assert len(await _actions(session_factory, "ai.default_class.update")) == 1
    assert (
        admin_web.put(
            settings_url, json={"default_document_class": 5}, headers=_csrf(admin_web)
        ).status_code
        == 422
    )

    await _signed_in(web, session_factory)
    assert (
        web.put(settings_url, json={"default_document_class": 3}, headers=_csrf(web)).status_code
        == 403
    )
    uploaded = web.post(
        UPLOAD, files={"file": ("a.pdf", text_pdf("Hallo"), "application/pdf")}, headers=_csrf(web)
    ).json()
    assert web.get(f"{DOCS}/{uploaded['id']}").json()["privacy_class"] == 3


async def test_invalid_stored_default_counts_as_strict(session_factory: Factory) -> None:
    async with session_factory() as db:
        assert await admin.default_document_class(db) == 1
