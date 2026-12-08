"""Admin management of AI providers and models (#31, ADR-0008) against PostgreSQL."""

import json
import uuid
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai.admin import associated_data
from digarta.ai.models import AIProviderRecord
from digarta.api.v1.paperless import get_outbound_client
from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.core.crypto import generate_key, read_key_file
from digarta.core.deps import get_now
from digarta.main import create_app
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
ADMIN = "/api/v1/admin/ai-providers"
API_KEY = "s" * 48  # synthetic placeholder


class FakeLLM:
    """Answers model listings like an OpenAI-compatible server and like Ollama."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.status = 200

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx2.Response(self.status)
        if request.url.path.endswith("/v1/models"):
            return httpx2.Response(
                200, content=json.dumps({"data": [{"id": "gpt-x"}, {"id": "mini"}]})
            )
        if request.url.path.endswith("/api/tags"):
            return httpx2.Response(200, content=json.dumps({"models": [{"name": "qwen2.5:0.5b"}]}))
        if request.url.path.endswith("/api/show"):
            return httpx2.Response(
                200, content=json.dumps({"model_info": {"qwen2.context_length": 32768}})
            )
        return httpx2.Response(404)


async def _resolve(host: str, port: int) -> Sequence[str]:
    return {"ollama": ["172.18.0.7"], "api.example": ["93.184.215.14"]}.get(host, [])


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM ai_providers"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "digarta.key"
    path.write_text(generate_key())
    return path


@pytest.fixture
def settings(database_url: str, key_file: Path) -> Settings:
    return Settings(
        database_url=database_url, secret_key_file=key_file, paperless_check_rate_limit=3
    )


@pytest.fixture
def llm() -> FakeLLM:
    return FakeLLM()


def _make(settings: Settings, llm: FakeLLM) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: Clock(datetime.now(UTC)).now
    app.dependency_overrides[get_outbound_client] = lambda: OutboundClient(
        allowlist=Allowlist.parse(["ollama"]),
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(llm),
    )
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def web(settings: Settings, llm: FakeLLM) -> Iterator[TestClient]:
    with _make(settings, llm) as client:
        yield client


async def _admin(web: TestClient, factory: Factory) -> None:
    await _signed_in(web, factory, role=Role.ADMIN)


def _post(web: TestClient, **body: Any) -> Any:
    return web.post(ADMIN, json=body, headers=_csrf(web))


async def test_providers_and_models(
    web: TestClient,
    session_factory: Factory,
    llm: FakeLLM,
    key_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _admin(web, session_factory)
    created = _post(
        web,
        name="Cloud",
        kind="openai_compatible",
        base_url="https://api.example/v1/",
        external=False,
        api_key=API_KEY,
    )
    assert created.status_code == 201, created.text
    cloud = created.json()
    assert (cloud["base_url"], cloud["external"], cloud["has_api_key"], cloud["target_status"]) == (
        "https://api.example/v1",
        True,
        True,
        "ok",
    )  # a public address is always external
    assert API_KEY not in created.text

    discovered = web.post(f"{ADMIN}/{cloud['id']}/discover", headers=_csrf(web))
    assert discovered.json() == [
        {"name": "gpt-x", "context_tokens": None, "added": False},
        {"name": "mini", "context_tokens": None, "added": False},
    ]
    assert llm.requests[-1].headers["authorization"] == f"Bearer {API_KEY}"

    model = web.post(
        f"{ADMIN}/{cloud['id']}/models",
        json={"name": "gpt-x", "context_tokens": 128000, "max_output_tokens": 2048},
        headers=_csrf(web),
    )
    assert model.status_code == 201, model.text
    assert (model.json()["display_name"], model.json()["structured_output"]) == (
        "gpt-x",
        "json_schema",
    )
    again = web.post(f"{DISCOVER(cloud)}", headers=_csrf(web)).json()
    assert again[0]["added"] is True

    local = _post(web, name="Heim", kind="ollama", base_url="http://ollama:11434", external=False)
    assert (local.json()["external"], local.json()["has_api_key"]) == (False, False)
    found = web.post(f"{ADMIN}/{local.json()['id']}/discover", headers=_csrf(web)).json()
    assert found == [{"name": "qwen2.5:0.5b", "context_tokens": 32768, "added": False}]

    listed = web.get(ADMIN).json()
    assert [(p["name"], len(p["models"])) for p in listed] == [("Cloud", 1), ("Heim", 0)]

    async with session_factory() as db:
        stored = await db.get_one(AIProviderRecord, uuid.UUID(cloud["id"]))
    assert stored.api_key_ciphertext is not None
    assert API_KEY.encode() not in stored.api_key_ciphertext
    box = read_key_file(key_file)
    assert (
        box.decrypt(stored.api_key_ciphertext, stored.key_id or "", associated_data(stored.id))
        == API_KEY
    )
    async with session_factory() as db:
        details = " ".join(
            str(e.details)
            for e in await db.scalars(select(AuditEvent).where(AuditEvent.action.like("ai_%")))
        )
    assert API_KEY not in details + capsys.readouterr().out


def DISCOVER(provider: dict[str, Any]) -> str:  # noqa: N802 - tiny URL helper
    return f"{ADMIN}/{provider['id']}/discover"


async def test_update_key_and_flags(web: TestClient, session_factory: Factory) -> None:
    await _admin(web, session_factory)
    provider = _post(
        web, name="Heim", kind="ollama", base_url="http://ollama:11434", external=False
    ).json()
    url = f"{ADMIN}/{provider['id']}"
    updated = web.patch(
        url,
        json={"external": True, "enabled": False, "api_key": API_KEY, "name": "Proxy"},
        headers=_csrf(web),
    ).json()
    assert (updated["external"], updated["enabled"], updated["has_api_key"], updated["name"]) == (
        True,
        False,
        True,
        "Proxy",
    )
    cleared = web.patch(
        url, json={"clear_api_key": True, "external": False}, headers=_csrf(web)
    ).json()
    assert (cleared["has_api_key"], cleared["external"]) == (False, False)
    public = web.patch(url, json={"base_url": "https://api.example/v1"}, headers=_csrf(web)).json()
    assert public["external"] is True
    unknown = web.patch(url, json={"base_url": "http://nowhere.example"}, headers=_csrf(web)).json()
    assert unknown["target_status"] == "unresolvable"


async def test_model_settings(web: TestClient, session_factory: Factory) -> None:
    await _admin(web, session_factory)
    provider = _post(web, name="Heim", kind="ollama", base_url="http://ollama:11434").json()
    models = f"{ADMIN}/{provider['id']}/models"
    model = web.post(
        models,
        json={
            "name": "qwen2.5:0.5b",
            "display_name": "Qwen klein",
            "structured_output": "json_object",
            "context_tokens": 4096,
            "max_output_tokens": 512,
            "timeout_seconds": 60,
        },
        headers=_csrf(web),
    ).json()
    url = f"{models}/{model['id']}"
    changed = web.patch(
        url, json={"enabled": False, "max_output_tokens": 256}, headers=_csrf(web)
    ).json()
    assert (changed["enabled"], changed["max_output_tokens"], changed["context_tokens"]) == (
        False,
        256,
        4096,
    )
    too_big = web.patch(url, json={"max_output_tokens": 8192}, headers=_csrf(web))
    assert (too_big.status_code, too_big.json()["detail"]) == (422, "invalid_limits")
    assert (
        web.post(
            models,
            json={"name": "x", "context_tokens": 1024, "max_output_tokens": 2048},
            headers=_csrf(web),
        ).status_code
        == 422
    )
    duplicate = web.post(models, json={"name": "qwen2.5:0.5b"}, headers=_csrf(web))
    assert (duplicate.status_code, duplicate.json()["detail"]) == (409, "model_exists")
    assert web.delete(url, headers=_csrf(web)).status_code == 204
    assert web.delete(url, headers=_csrf(web)).status_code == 404
    other = _post(web, name="Andere", kind="ollama", base_url="http://ollama:11434").json()
    kept = web.post(models, json={"name": "kept"}, headers=_csrf(web)).json()
    assert (
        web.patch(
            f"{ADMIN}/{other['id']}/models/{kept['id']}", json={}, headers=_csrf(web)
        ).status_code
        == 404
    )
    assert (
        web.post(
            f"{ADMIN}/{uuid.uuid4()}/models", json={"name": "x"}, headers=_csrf(web)
        ).status_code
        == 404
    )
    assert web.delete(f"{ADMIN}/{provider['id']}", headers=_csrf(web)).status_code == 204
    assert web.delete(f"{ADMIN}/{provider['id']}", headers=_csrf(web)).status_code == 404
    assert web.patch(f"{ADMIN}/{provider['id']}", json={}, headers=_csrf(web)).status_code == 404


async def test_validation_and_conflicts(web: TestClient, session_factory: Factory) -> None:
    await _admin(web, session_factory)
    _post(web, name="Heim", kind="ollama", base_url="http://ollama:11434")
    duplicate = _post(web, name="Heim", kind="ollama", base_url="http://ollama:11434")
    assert (duplicate.status_code, duplicate.json()["detail"]) == (409, "name_taken")
    other = _post(web, name="Zweit", kind="ollama", base_url="http://ollama:11434").json()
    renamed = web.patch(f"{ADMIN}/{other['id']}", json={"name": "Heim"}, headers=_csrf(web))
    assert (renamed.status_code, renamed.json()["detail"]) == (409, "name_taken")
    bad = _post(web, name="X", kind="ollama", base_url="ftp://ollama")
    assert (bad.status_code, bad.json()["detail"]) == (422, "invalid_url")
    assert _post(web, name="X", kind="other", base_url="http://ollama").status_code == 422


@pytest.mark.parametrize(
    ("status", "http", "code"),
    [(401, 409, "key_rejected"), (500, 502, "invalid_response"), (429, 502, "rate_limited")],
)
async def test_discover_errors(
    web: TestClient, session_factory: Factory, llm: FakeLLM, status: int, http: int, code: str
) -> None:
    await _admin(web, session_factory)
    provider = _post(web, name="Heim", kind="ollama", base_url="http://ollama:11434").json()
    llm.status = status
    response = web.post(DISCOVER(provider), headers=_csrf(web))
    assert (response.status_code, response.json()["detail"]) == (http, code)


async def test_discover_limits_and_keys(
    web: TestClient, settings: Settings, llm: FakeLLM, session_factory: Factory
) -> None:
    await _admin(web, session_factory)
    provider = _post(
        web, name="Heim", kind="ollama", base_url="http://ollama:11434", api_key=API_KEY
    ).json()
    assert web.post(f"{ADMIN}/{uuid.uuid4()}/discover", headers=_csrf(web)).status_code == 404
    async with session_factory() as db:
        await db.execute(update(AIProviderRecord).values(key_id="00000000"))
        await db.commit()
    unreadable = web.post(DISCOVER(provider), headers=_csrf(web))
    assert (unreadable.status_code, unreadable.json()["detail"]) == (409, "key_unreadable")
    web.post(DISCOVER(provider), headers=_csrf(web))  # third check of the limit of 3
    throttled = web.post(DISCOVER(provider), headers=_csrf(web))
    assert throttled.status_code == 429
    no_key = Settings(database_url=settings.database_url)
    with _make(no_key, llm) as other:
        await _signed_in(other, session_factory, role=Role.ADMIN)
        keyed = other.post(
            ADMIN,
            json={
                "name": "K",
                "kind": "ollama",
                "base_url": "http://ollama:11434",
                "api_key": API_KEY,
            },
            headers=_csrf(other),
        )
        assert (keyed.status_code, keyed.json()["detail"]) == (503, "encryption_unavailable")
        locked = other.post(DISCOVER(provider), headers=_csrf(other))
        assert (locked.status_code, locked.json()["detail"]) == (503, "encryption_unavailable")


async def test_users_see_only_enabled_models(
    web: TestClient, settings: Settings, llm: FakeLLM, session_factory: Factory
) -> None:
    await _admin(web, session_factory)
    on = _post(
        web, name="Heim", kind="ollama", base_url="http://ollama:11434", external=False
    ).json()
    off = _post(
        web, name="Cloud", kind="openai_compatible", base_url="https://api.example/v1"
    ).json()
    web.post(
        f"{ADMIN}/{on['id']}/models",
        json={"name": "a", "display_name": "Lokal A"},
        headers=_csrf(web),
    )
    disabled = web.post(
        f"{ADMIN}/{on['id']}/models", json={"name": "b", "enabled": False}, headers=_csrf(web)
    )
    assert disabled.json()["enabled"] is False
    web.post(f"{ADMIN}/{off['id']}/models", json={"name": "c"}, headers=_csrf(web))
    cloud = web.post(
        f"{ADMIN}/{off['id']}/models",
        json={"name": "d", "display_name": "Cloud D"},
        headers=_csrf(web),
    ).json()
    assert cloud["enabled"] is True
    web.patch(
        f"{ADMIN}/{off['id']}/models/{cloud['id']}", json={"enabled": True}, headers=_csrf(web)
    )
    with _make(settings, llm) as user:
        await _signed_in(user, session_factory)
        listed = user.get("/api/v1/ai/models").json()
        assert [(m["display_name"], m["provider_name"], m["external"]) for m in listed] == [
            ("c", "Cloud", True),
            ("Cloud D", "Cloud", True),
            ("Lokal A", "Heim", False),
        ]
        web.patch(f"{ADMIN}/{off['id']}", json={"enabled": False}, headers=_csrf(web))
        assert [m["display_name"] for m in user.get("/api/v1/ai/models").json()] == ["Lokal A"]
        assert user.get(ADMIN).status_code == 403
        assert (
            user.post(
                ADMIN,
                json={"name": "x", "kind": "ollama", "base_url": "http://o"},
                headers=_csrf(user),
            ).status_code
            == 403
        )
        assert user.post(DISCOVER(on), headers=_csrf(user)).status_code == 403


async def test_session_csrf_and_audit(web: TestClient, session_factory: Factory) -> None:
    await _admin(web, session_factory)
    assert (
        web.post(
            ADMIN, json={"name": "x", "kind": "ollama", "base_url": "http://ollama"}
        ).status_code
        == 403
    )
    key = _create(web)["key"]
    assert web.get(ADMIN, headers={"Authorization": f"Bearer {key}"}).status_code == 401
    assert (
        web.get("/api/v1/ai/models", headers={"Authorization": f"Bearer {key}"}).status_code == 401
    )
    provider = _post(web, name="Heim", kind="ollama", base_url="http://ollama:11434").json()
    model = web.post(
        f"{ADMIN}/{provider['id']}/models", json={"name": "a"}, headers=_csrf(web)
    ).json()
    web.patch(
        f"{ADMIN}/{provider['id']}/models/{model['id']}",
        json={"enabled": False},
        headers=_csrf(web),
    )
    web.delete(f"{ADMIN}/{provider['id']}/models/{model['id']}", headers=_csrf(web))
    web.patch(f"{ADMIN}/{provider['id']}", json={"enabled": False}, headers=_csrf(web))
    web.delete(f"{ADMIN}/{provider['id']}", headers=_csrf(web))
    async with session_factory() as db:
        actions = [
            e.action
            for e in await db.scalars(
                select(AuditEvent)
                .where(AuditEvent.object_id.in_([provider["id"], model["id"]]))
                .order_by(AuditEvent.id)
            )
        ]
    assert actions == [
        "ai_provider.create",
        "ai_model.create",
        "ai_model.update",
        "ai_model.delete",
        "ai_provider.update",
        "ai_provider.delete",
    ]


@pytest.mark.parametrize("length", [512, 513, 800, 4096])
async def test_long_keys_are_stored_and_sent_whole(
    length: int,
    web: TestClient,
    session_factory: Factory,
    llm: FakeLLM,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """0.8.0: provider tokens of e.g. 800 characters (IONOS) are kept complete (synthetic)."""
    await _admin(web, session_factory)
    key = ("sk-" + "Ab3_.-" * 700)[:length]
    created = _post(
        web,
        name=f"Lang {length}",
        kind="openai_compatible",
        base_url="https://api.example/v1",
        external=True,
        api_key=key,
    )
    assert created.status_code == 201, created.text
    provider = created.json()
    web.post(f"{ADMIN}/{provider['id']}/discover", headers=_csrf(web))
    assert llm.requests[-1].headers["authorization"] == f"Bearer {key}"
    # Replacing the key works the same way.
    replaced = key[::-1]
    patched = web.patch(f"{ADMIN}/{provider['id']}", json={"api_key": replaced}, headers=_csrf(web))
    assert patched.status_code == 200, patched.text
    web.post(f"{ADMIN}/{provider['id']}/discover", headers=_csrf(web))
    assert llm.requests[-1].headers["authorization"] == f"Bearer {replaced}"
    assert key not in created.text + patched.text
    async with session_factory() as db:
        events = list(await db.scalars(select(AuditEvent)))
    assert all(key not in str(e.details) and replaced not in str(e.details) for e in events)
    assert key not in capsys.readouterr().out


async def test_too_long_keys_are_refused_without_echo(
    web: TestClient, session_factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    await _admin(web, session_factory)
    key = "sk-" + "x" * 4094  # 4097 characters
    refused = _post(
        web,
        name="Zu lang",
        kind="openai_compatible",
        base_url="https://api.example/v1",
        external=True,
        api_key=key,
    )
    assert refused.status_code == 422
    assert key not in refused.text  # the value is never echoed back (0.8.0)
    [error] = refused.json()["detail"]
    assert (error["type"], error["loc"][-1], error["ctx"]["max_length"]) == (
        "too_long",
        "api_key",
        4096,
    )
    assert "input" not in error
    assert key not in capsys.readouterr().out
