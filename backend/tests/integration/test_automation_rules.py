"""Automation rules (0.7.0 sprint 2a, ADR-0019) against PostgreSQL: management, the admin's
permission, the API key of an upload and the privacy class at upload. Synthetic data only."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai.models import AIModel, SystemSettings
from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.ingestion.models import Document
from digarta.rules.models import AutomationRun
from digarta.users.models import Role, User
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_revisions_api import _cache
from tests.integration.test_suggestions import _model
from tests.integration.test_upload_api import UPLOAD, _client, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
RULES = "/api/v1/rules/automations"
USERS = "/api/v1/admin/users"


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM ai_providers"))
        await connection.execute(
            text(
                "UPDATE system_settings SET default_document_class = 1, external_ai_enabled = true"
            )
        )


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, upload_rate_limit=50)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


def _rule(web: TestClient, name: str, conditions: list[dict[str, Any]], **actions: Any) -> Any:
    return web.post(
        RULES,
        json={"name": name, "conditions": conditions, "actions": actions},
        headers=_csrf(web),
    )


async def _allow(factory: Factory, user_id: uuid.UUID, allowed: bool = True) -> None:
    async with factory() as db:
        await db.execute(update(User).where(User.id == user_id).values(automation_allowed=allowed))
        await db.commit()


def _upload(web: TestClient, headers: dict[str, str] | None = None) -> str:
    response = web.post(
        UPLOAD,
        files={"file": ("scan.pdf", synthetic_pdf(), "application/pdf")},
        headers=headers if headers is not None else _csrf(web),
    )
    assert response.status_code == 201, response.text
    document_id: str = response.json()["id"]
    return document_id


async def _document(factory: Factory, document_id: str) -> Document:
    async with factory() as db:
        return await db.get_one(Document, uuid.UUID(document_id))


async def test_rules_are_managed_by_their_owner(
    web: TestClient, settings: Settings, session_factory: Factory
) -> None:
    user = await _signed_in(web, session_factory)
    key = _create(web)
    stricter = _rule(web, "Scans streng", [{"kind": "api_key", "id": key["id"]}], privacy_class=1)
    assert stricter.status_code == 201, stricter.text
    created = stricter.json()
    assert (created["position"], created["enabled"], created["valid"]) == (1, True, True)
    # Rules only through a signed-in session with CSRF; never with an API key.
    assert web.post(RULES, json={}).status_code == 403
    with_key = web.post(
        RULES,
        json={
            "name": "x",
            "conditions": [{"kind": "source", "value": "api"}],
            "actions": {"privacy_class": 1},
        },
        headers={"Authorization": f"Bearer {key['key']}"},
    )
    assert with_key.status_code in {401, 403}
    # Mass assignment and unknown actions are refused.
    extra = web.post(
        RULES,
        json={
            "name": "x",
            "owner_id": str(uuid.uuid4()),
            "conditions": [{"kind": "source", "value": "api"}],
            "actions": {"privacy_class": 1},
        },
        headers=_csrf(web),
    )
    assert extra.status_code == 422
    script = _rule(web, "x", [{"kind": "source", "value": "api"}], script="rm -rf /")
    assert script.status_code == 422

    second = _rule(web, "Mails", [{"kind": "file_kind", "value": "eml"}], privacy_class=1).json()
    order = web.put(
        f"{RULES}/order", json={"ids": [second["id"], created["id"]]}, headers=_csrf(web)
    )
    assert [r["name"] for r in order.json()] == ["Mails", "Scans streng"]
    wrong = web.put(f"{RULES}/order", json={"ids": [second["id"]]}, headers=_csrf(web))
    assert wrong.json()["detail"] == "invalid_order"

    url = f"{RULES}/{second['id']}"
    stale = web.put(url, json={"version": 99, "enabled": False}, headers=_csrf(web))
    assert stale.json()["detail"] == "conflict"
    current = next(r for r in order.json() if r["id"] == second["id"])  # reordered: new version
    renamed = web.put(
        url,
        json={"version": current["version"], "name": "E-Mails", "enabled": False},
        headers=_csrf(web),
    ).json()
    assert (renamed["name"], renamed["enabled"]) == ("E-Mails", False)

    with _client(settings, Clock(datetime.now(UTC))) as other:
        await _signed_in(other, session_factory)
        assert other.get(RULES).json() == []
        assert (
            other.put(url, json={"version": 1, "enabled": True}, headers=_csrf(other)).status_code
            == 404
        )
        assert other.delete(url, headers=_csrf(other)).status_code == 404
        # Someone else's API key cannot be referenced.
        foreign = _rule(other, "x", [{"kind": "api_key", "id": key["id"]}], privacy_class=1)
        assert (foreign.status_code, foreign.json()["problems"]) == (422, ["unknown_api_key"])
        test = other.post(
            f"{RULES}/test", json={"document_id": str(uuid.uuid4())}, headers=_csrf(other)
        )
        assert test.status_code == 404

    assert web.delete(url, headers=_csrf(web)).status_code == 204
    async with session_factory() as db:
        actions = list(
            await db.scalars(
                select(AuditEvent.action).where(
                    AuditEvent.actor_user_id == user.id, AuditEvent.action.like("automation.%")
                )
            )
        )
    assert actions == [
        "automation.create",
        "automation.create",
        "automation.reorder",
        "automation.update",
        "automation.delete",
    ]


async def test_sensitive_actions_need_the_admins_permission(
    web: TestClient, settings: Settings, session_factory: Factory
) -> None:
    user = await _signed_in(web, session_factory)
    instance_id = await _cache(session_factory, user.id)
    model_id = await _model(session_factory)
    api = [{"kind": "source", "value": "api"}]
    denied = _rule(
        web,
        "Alles automatisch",
        api,
        privacy_class=3,
        instance_id=str(instance_id),
        suggest={"mode": "ai", "model_id": str(model_id)},
        auto_approve={"enabled": True},
        auto_export=True,
    )
    assert (denied.status_code, denied.json()) == (
        403,
        {"detail": "not_allowed", "problems": ["lower_class", "ai", "approve", "export"]},
    )
    # Metadata, raising the class and rules-only suggestions need no permission.
    harmless = _rule(
        web,
        "Metadaten",
        api,
        privacy_class=1,
        instance_id=str(instance_id),
        consequences=[{"kind": "set_document_type", "id": 2}],
        suggest={"mode": "rules"},
    )
    assert harmless.status_code == 201, harmless.text

    with _client(settings, Clock(datetime.now(UTC))) as admin:
        await _signed_in(admin, session_factory, role=Role.ADMIN)
        assert web.get(USERS).status_code == 403  # admins only
        listed = {u["username"]: u for u in admin.get(USERS).json()}
        assert listed[user.username]["automation_allowed"] is False
        granted = admin.put(
            f"{USERS}/{user.id}/automation", json={"allowed": True}, headers=_csrf(admin)
        )
        assert granted.json()["automation_allowed"] is True
        assert (
            admin.put(
                f"{USERS}/{uuid.uuid4()}/automation", json={"allowed": True}, headers=_csrf(admin)
            ).status_code
            == 404
        )
    assert web.get("/api/v1/auth/me").json()["automation_allowed"] is True

    allowed = _rule(
        web,
        "Alles automatisch",
        api,
        privacy_class=3,
        instance_id=str(instance_id),
        suggest={"mode": "ai", "model_id": str(model_id)},
        auto_approve={"enabled": True, "document_types": [2]},
        auto_export=True,
    )
    assert allowed.status_code == 201, allowed.text
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "user.automation", AuditEvent.object_id == str(user.id)
            )
        )
    assert event is not None
    assert event.details == {"updated": True}

    invalid = _rule(
        web,
        "Kaputt",
        api,
        instance_id=str(instance_id),
        consequences=[{"kind": "add_tags", "ids": [999]}],
        suggest={"mode": "ai", "model_id": str(uuid.uuid4())},
        auto_approve={"enabled": True, "document_types": [77]},
    )
    assert (invalid.status_code, invalid.json()["problems"]) == (
        422,
        ["model_unavailable", "unknown_tag:999", "unknown_document_type:77"],
    )
    other_instance = _rule(web, "Fremd", api, instance_id=str(uuid.uuid4()))
    assert other_instance.json()["problems"] == ["not_connected"]


async def test_the_upload_knows_its_api_key_and_rules_set_the_class(
    web: TestClient, settings: Settings, session_factory: Factory
) -> None:
    user = await _signed_in(web, session_factory)
    key = _create(web, "Scanner")
    other_key = _create(web, "Telefon")
    bearer = {"Authorization": f"Bearer {key['key']}"}
    await _allow(session_factory, user.id)  # the admin allowed it when the rule was saved
    lowering = _rule(
        web, "Scanner: Klasse 3", [{"kind": "api_key", "id": key["id"]}], privacy_class=3
    )
    assert lowering.status_code == 201, lowering.text
    _rule(web, "Mail-Inhalt", [{"kind": "text_contains", "text": "Gehalt"}], privacy_class=1)
    await _allow(session_factory, user.id, allowed=False)  # ... and took it back later

    # Without the permission the class is not lowered; the run records why.
    blocked_id = _upload(web, bearer)
    blocked = await _document(session_factory, blocked_id)
    assert (blocked.privacy_class, blocked.api_key_id, blocked.source) == (
        1,
        uuid.UUID(str(key["id"])),
        "api",
    )
    async with session_factory() as db:
        run = await db.scalar(select(AutomationRun).where(AutomationRun.document_id == blocked.id))
    assert run is not None
    assert run.status == "waiting"  # the content rule decides after text recognition
    [step] = run.steps
    matched, pending = step["matched"], step["pending"]
    assert isinstance(matched, list)
    assert isinstance(pending, list)
    assert step["step"] == "intake"
    assert step["blocked"] == [
        {"rule": matched[0], "action": "lower_class", "reason": "not_allowed"}
    ]
    assert len(pending) == 1

    await _allow(session_factory, user.id)
    lowered = await _document(session_factory, _upload(web, bearer))
    assert lowered.privacy_class == 3
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "automation.privacy_class",
                AuditEvent.object_id == str(lowered.id),
            )
        )
    assert event is not None
    assert (event.details or {})["privacy_class"] == 3

    # Another key, a web upload: the rule does not match; the client cannot claim a key.
    other = await _document(
        session_factory, _upload(web, {"Authorization": f"Bearer {other_key['key']}"})
    )
    assert (other.privacy_class, other.api_key_id) == (1, uuid.UUID(str(other_key["id"])))
    claim = web.post(
        UPLOAD,
        files={"file": ("scan.pdf", synthetic_pdf(), "application/pdf")},
        data={"api_key_id": str(key["id"])},
        headers=_csrf(web),
    )
    assert claim.status_code == 400  # exactly one field "file": nothing else is read
    plain = await _document(session_factory, _upload(web))
    assert (plain.api_key_id, plain.source, plain.privacy_class) == (None, "web", 1)

    # A revoked permission applies at once.
    await _allow(session_factory, user.id, allowed=False)
    again = await _document(session_factory, _upload(web, bearer))
    assert again.privacy_class == 1


async def test_raising_the_class_needs_no_permission_and_strictest_wins(
    web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    async with session_factory() as db:
        await db.execute(update(SystemSettings).values(default_document_class=3))
        await db.commit()
    key = _create(web)
    _rule(web, "API: Klasse 2", [{"kind": "source", "value": "api"}], privacy_class=2)
    _rule(web, "Schlüssel: Klasse 1", [{"kind": "api_key", "id": key["id"]}], privacy_class=1)
    document = await _document(
        session_factory, _upload(web, {"Authorization": f"Bearer {key['key']}"})
    )
    assert document.privacy_class == 1
    plain = await _document(session_factory, _upload(web))  # web upload: no rule matches
    assert plain.privacy_class == 3
    async with session_factory() as db:
        assert (
            await db.scalar(select(AutomationRun).where(AutomationRun.document_id == plain.id))
            is None
        )


async def test_dry_run_changes_nothing(web: TestClient, session_factory: Factory) -> None:
    user = await _signed_in(web, session_factory)
    await _allow(session_factory, user.id)
    instance_id = await _cache(session_factory, user.id)
    model_id = await _model(session_factory)  # a class 1 model
    async with session_factory() as db:
        await db.execute(update(AIModel).where(AIModel.id == model_id).values(privacy_class=3))
        await db.commit()
    key = _create(web)
    rule = _rule(
        web,
        "Scanner",
        [{"kind": "api_key", "id": key["id"]}],
        privacy_class=1,
        instance_id=str(instance_id),
        consequences=[{"kind": "add_tags", "ids": [3]}],
        suggest={"mode": "ai", "model_id": str(model_id)},
        auto_export=True,
    ).json()
    document_id = _upload(web, {"Authorization": f"Bearer {key['key']}"})
    async with session_factory() as db:
        before = (await db.get_one(Document, uuid.UUID(document_id))).version
    report = web.post(f"{RULES}/test", json={"document_id": document_id}, headers=_csrf(web)).json()
    assert report["matched"] == [rule["id"]]
    assert (report["privacy_class"], report["suggest"], report["auto_export"]) == (1, "ai", True)
    assert report["model_problem"] == "privacy_class"  # a class 3 model may not see class 1
    assert report["tags"] == [3]
    assert report["allowed"] is True
    async with session_factory() as db:
        after = await db.get_one(Document, uuid.UUID(document_id))
        jobs = await db.scalar(
            text("SELECT count(*) FROM procrastinate_jobs WHERE task_name = 'suggest_metadata'")
        )
    assert (after.version, after.state, jobs) == (before, "OCR_PENDING", 0)
