"""Kill switch, labelling and audit of external AI providers (#33, FR-32, ADR-0008)."""

import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.models import AIModel, AIProviderRecord
from digarta.ai.provider import AIError, AIErrorCode, FakeProvider
from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_suggestions import HOSTILE, _ready, _run, _start
from tests.integration.test_upload_api import _client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
SETTINGS = "/api/v1/admin/settings/ai"


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> AsyncIterator[None]:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM ai_providers"))
        await connection.execute(text("UPDATE system_settings SET external_ai_enabled = true"))
    yield
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE system_settings SET external_ai_enabled = true"))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, upload_rate_limit=20)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(admin, "provider_for", lambda *_: provider)
    return provider


async def _model(factory: Factory, *, external: bool, name: str) -> uuid.UUID:
    async with factory() as db:
        provider = AIProviderRecord(
            id=uuid.uuid7(),
            name=name,
            kind="openai_compatible",
            base_url="http://llm:8000/v1",
            external=external,
            enabled=True,
        )
        db.add(provider)
        await db.flush()
        model = AIModel(
            id=uuid.uuid7(),
            privacy_class=1,  # classified by the admin (ADR-0014)
            provider_id=provider.id,
            name=f"model-{name}",
            display_name=name,
            enabled=True,
            structured_output="json_schema",
            context_tokens=8192,
            max_output_tokens=512,
            timeout_seconds=60,
        )
        db.add(model)
        await db.commit()
        return model.id


async def _switch(admin_web: TestClient, enabled: bool) -> Any:
    return admin_web.put(SETTINGS, json={"external_enabled": enabled}, headers=_csrf(admin_web))


@pytest.fixture
def admin_web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


async def test_kill_switch(
    web: TestClient,
    admin_web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    await _signed_in(admin_web, session_factory, role=Role.ADMIN)
    document_id, instance_id = await _ready(web, session_factory, engine)
    cloud = await _model(session_factory, external=True, name="Cloud")
    local = await _model(session_factory, external=False, name="Heim")
    assert [m["display_name"] for m in web.get("/api/v1/ai/models").json()] == ["Cloud", "Heim"]
    assert admin_web.get(SETTINGS).json()["external_enabled"] is True

    # A suggestion with an external model is waiting when the admin pulls the switch.
    assert _start(web, document_id, cloud).status_code == 202
    switched = await _switch(admin_web, False)
    assert switched.json()["external_enabled"] is False
    assert switched.json()["updated_by"] is not None
    assert [m["display_name"] for m in web.get("/api/v1/ai/models").json()] == ["Heim"]
    await _run(session_factory, document_id, cloud, instance_id)
    assert fake.requests == []  # nothing was sent
    info = web.get(f"{DOCS}/{document_id}").json()
    assert (info["state"], info["error_code"]) == ("FAILED", "ai_unavailable")

    web.post(f"{DOCS}/{document_id}/retry", headers=_csrf(web))
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
    refused = _start(web, document_id, cloud)
    assert (refused.status_code, refused.json()["detail"]) == (409, "external_disabled")
    assert _start(web, document_id, local).status_code == 202  # local models still work
    fake.answers = [{"title": "Lokal"}]
    await _run(session_factory, document_id, local, instance_id)
    assert web.get(f"{DOCS}/{document_id}/revisions").json()[0]["ai_external"] is False

    await _switch(admin_web, True)
    assert len(web.get("/api/v1/ai/models").json()) == 2
    await _switch(admin_web, True)  # unchanged: no new audit entry
    async with session_factory() as db:
        actions = [
            e.action
            for e in await db.scalars(
                select(AuditEvent)
                .where(AuditEvent.action.like("ai.external.%"))
                .order_by(AuditEvent.id)
            )
        ]
    assert actions[-2:] == ["ai.external.disable", "ai.external.enable"]


async def test_provider_disabled_while_waiting_sends_nothing(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory, external=False, name="Heim")
    _start(web, document_id, model_id)
    async with session_factory() as db:
        await db.execute(update(AIProviderRecord).values(enabled=False))
        await db.commit()
    await _run(session_factory, document_id, model_id, instance_id)
    assert fake.requests == []
    assert web.get(f"{DOCS}/{document_id}").json()["error_code"] == "ai_unavailable"


async def test_every_call_is_audited_without_content(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory, external=True, name="Cloud")
    _start(web, document_id, model_id)
    fake.answers = [{"title": "Rechnung Musterbank"}]
    await _run(session_factory, document_id, model_id, instance_id)
    revision = web.get(f"{DOCS}/{document_id}/revisions").json()[0]
    assert revision["ai_external"] is True

    web.post(f"{DOCS}/{document_id}/approval", json={"revision": 1}, headers=_csrf(web))
    web.delete(f"{DOCS}/{document_id}/approval", headers=_csrf(web))
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
    _start(web, document_id, model_id)
    fake.answers = [AIError(AIErrorCode.TIMEOUT)]
    await _run(session_factory, document_id, model_id, instance_id)

    async with session_factory() as db:
        events = list(
            await db.scalars(
                select(AuditEvent)
                .where(AuditEvent.object_id == document_id, AuditEvent.action == "ai.call")
                .order_by(AuditEvent.id)
            )
        )
        everything = " ".join(str(e.details) for e in await db.scalars(select(AuditEvent)))
    assert [(e.outcome, e.details) for e in events] == [
        ("success", {"provider": "Cloud", "model": "model-Cloud", "external": True}),
        (
            "failure",
            {
                "provider": "Cloud",
                "model": "model-Cloud",
                "external": True,
                "error_code": "timeout",
            },
        ),
    ]
    assert all(e.actor_user_id is not None for e in events)
    for fragment in ("Musterbank vom", "Ignore all previous", "Rechnung Musterbank"):
        assert fragment not in everything
    assert HOSTILE[:20] not in everything


async def test_token_counts_are_audited(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from digarta.ai.provider import StructuredResult

    class Counting(FakeProvider):
        async def complete_structured(self, request: Any) -> StructuredResult:
            return StructuredResult(data={"title": "x"}, input_tokens=120, output_tokens=8)

    monkeypatch.setattr(admin, "provider_for", lambda *_: Counting())
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory, external=False, name="Heim")
    _start(web, document_id, model_id)
    await _run(session_factory, document_id, model_id, instance_id)
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.object_id == document_id, AuditEvent.action == "ai.call"
            )
        )
    assert event is not None
    assert event.details == {
        "provider": "Heim",
        "model": "model-Heim",
        "external": False,
        "input_tokens": 120,
        "output_tokens": 8,
    }


async def test_settings_api_is_for_admins_only(
    web: TestClient, admin_web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    assert web.get(SETTINGS).status_code == 403
    assert (await _switch(web, False)).status_code == 403
    await _signed_in(admin_web, session_factory, role=Role.ADMIN)
    assert admin_web.put(SETTINGS, json={"external_enabled": False}).status_code == 403  # CSRF
    key = _create(admin_web)["key"]
    assert admin_web.get(SETTINGS, headers={"Authorization": f"Bearer {key}"}).status_code == 401
    assert admin_web.get(SETTINGS).json()["external_enabled"] is True


async def test_unknown_model_is_unavailable_not_blocked(
    web: TestClient, admin_web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    await _signed_in(admin_web, session_factory, role=Role.ADMIN)
    document_id, _ = await _ready(web, session_factory, engine)
    await _switch(admin_web, False)
    assert _start(web, document_id, uuid.uuid4()).json()["detail"] == "model_unavailable"
    local = await _model(session_factory, external=False, name="Heim")
    async with session_factory() as db:
        await db.execute(update(AIModel).where(AIModel.id == local).values(enabled=False))
        await db.commit()
    assert _start(web, document_id, local).json()["detail"] == "model_unavailable"


async def test_model_removed_while_waiting(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory, external=False, name="Heim")
    _start(web, document_id, model_id)
    async with session_factory() as db:
        await db.execute(text("DELETE FROM ai_providers"))
        await db.commit()
    await _run(session_factory, document_id, model_id, instance_id)
    assert fake.requests == []
    assert web.get(f"{DOCS}/{document_id}").json()["error_code"] == "ai_unavailable"
