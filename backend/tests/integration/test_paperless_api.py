"""Paperless-ngx instances and per-user connections (#26, ADR-0011) against PostgreSQL.

Paperless-ngx is simulated with a mock transport behind the real outbound client, so the
SSRF checks, address pinning and token handling run unchanged.
"""

import json
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.api.v1.paperless import get_outbound_client
from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.core.crypto import generate_key, read_key_file
from digarta.core.deps import get_now
from digarta.main import create_app
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.paperless.connections import associated_data
from digarta.paperless.models import PaperlessConnection
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
ADMIN = "/api/v1/admin/paperless-instances"
USER = "/api/v1/paperless/instances"
TOKEN = "a" * 40  # synthetic placeholder in the shape of a Paperless-ngx token


class FakePaperless:
    """Answers /api/profile/ and /api/ui_settings/ like Paperless-ngx 3.5.1; records requests."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.valid_tokens = {TOKEN: "alice"}
        self.version = "3.5.1"
        self.fail: Exception | None = None
        self.ui_settings_status = 200  # 403: the user may not view UI settings

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.fail is not None:
            raise self.fail
        token = request.headers.get("authorization", "").removeprefix("Token ")
        if token not in self.valid_tokens:
            return httpx2.Response(
                401, content=b'{"detail":"Invalid token ' + token.encode() + b'"}'
            )
        if request.url.path.endswith("/ui_settings/") and self.ui_settings_status != 200:
            return httpx2.Response(self.ui_settings_status)
        return httpx2.Response(
            200,
            headers={"X-Version": self.version, "X-Api-Version": "10"},
            content=json.dumps(
                {"user": {"id": 2, "username": self.valid_tokens[token]}, "settings": {}}
            ),
        )


async def _resolve(host: str, port: int) -> Sequence[str]:
    return {"paperless": ["172.18.0.5"], "public.example": ["93.184.215.14"]}.get(host, [])


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "digarta.key"
    path.write_text(generate_key())
    return path


@pytest.fixture
def settings(database_url: str, key_file: Path) -> Settings:
    return Settings(
        database_url=database_url,
        secret_key_file=key_file,
        outbound_allowed_private=("paperless",),
        paperless_check_rate_limit=5,
    )


@pytest.fixture
def paperless() -> FakePaperless:
    return FakePaperless()


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 2, 9, 0, tzinfo=UTC))


def _make_client(settings: Settings, clock: Clock, paperless: FakePaperless) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: clock.now
    app.dependency_overrides[get_outbound_client] = lambda: OutboundClient(
        allowlist=settings.outbound_allowlist,
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(paperless),
    )
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def web(settings: Settings, clock: Clock, paperless: FakePaperless) -> Iterator[TestClient]:
    with _make_client(settings, clock, paperless) as client:
        yield client


@pytest.fixture
def admin_web(settings: Settings, clock: Clock, paperless: FakePaperless) -> Iterator[TestClient]:
    with _make_client(settings, clock, paperless) as client:
        yield client


async def _instance(
    admin_web: TestClient, factory: Factory, url: str = "http://paperless:8000", name: str = "Home"
) -> dict[str, Any]:
    if not admin_web.cookies:
        await _signed_in(admin_web, factory, role=Role.ADMIN)
    response = admin_web.post(ADMIN, json={"name": name, "base_url": url}, headers=_csrf(admin_web))
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _connect(web: TestClient, instance_id: str, token: str = TOKEN) -> Any:
    return web.put(f"{USER}/{instance_id}/connection", json={"token": token}, headers=_csrf(web))


async def _events(factory: Factory, prefix: str, object_id: str) -> list[AuditEvent]:
    async with factory() as db:
        return list(
            await db.scalars(
                select(AuditEvent)
                .where(AuditEvent.action.startswith(prefix), AuditEvent.object_id == object_id)
                .order_by(AuditEvent.id)
            )
        )


# --- Admin --------------------------------------------------------------------------------


async def test_admin_manages_instances(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    created = await _instance(admin_web, session_factory, "HTTP://Paperless:8000/base/")
    assert created["base_url"] == "http://paperless:8000/base"
    assert created["target_status"] == "ok"
    assert created["connections"] == 0

    await _signed_in(web, session_factory)
    assert _connect(web, created["id"]).status_code == 200

    listed = admin_web.get(ADMIN).json()
    assert [(i["name"], i["connections"], i["target_status"]) for i in listed] == [
        ("Home", 1, None)
    ]
    renamed = admin_web.patch(
        f"{ADMIN}/{created['id']}", json={"name": "Archive"}, headers=_csrf(admin_web)
    )
    assert renamed.status_code == 200
    assert (renamed.json()["name"], renamed.json()["connections"]) == ("Archive", 1)
    same_url = admin_web.patch(
        f"{ADMIN}/{created['id']}",
        json={"base_url": "http://PAPERLESS:8000/base"},
        headers=_csrf(admin_web),
    )
    assert same_url.json()["base_url"] == "http://paperless:8000/base"
    unchanged = admin_web.patch(f"{ADMIN}/{created['id']}", json={}, headers=_csrf(admin_web))
    assert unchanged.json()["name"] == "Archive"

    assert admin_web.delete(f"{ADMIN}/{created['id']}", headers=_csrf(admin_web)).status_code == 204
    assert web.get(USER).json()["instances"] == []
    async with session_factory() as db:
        assert await db.scalar(select(PaperlessConnection)) is None
    actions = [
        e.action for e in await _events(session_factory, "paperless_instance.", created["id"])
    ]
    assert actions == [
        "paperless_instance.create",
        "paperless_instance.update",
        "paperless_instance.delete",
    ]


async def test_new_url_resets_the_checks(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    _connect(web, created["id"])
    moved = admin_web.patch(
        f"{ADMIN}/{created['id']}",
        json={"base_url": "https://public.example"},
        headers=_csrf(admin_web),
    )
    assert moved.json()["target_status"] == "ok"
    connection = web.get(USER).json()["instances"][0]["connection"]
    assert (connection["checked_at"], connection["paperless_username"]) == (None, None)


@pytest.mark.parametrize(
    ("url", "status"),
    [
        ("http://10.1.2.3", "target_blocked"),
        ("http://public.example", "https_required"),
        ("https://nowhere.example", "unresolvable"),
        ("http://127.0.0.1:8000", "target_blocked"),
    ],
)
async def test_unusable_targets_are_saved_with_a_hint(
    admin_web: TestClient, session_factory: Factory, url: str, status: str
) -> None:
    created = await _instance(admin_web, session_factory, url)
    assert created["target_status"] == status


async def test_instance_validation(admin_web: TestClient, session_factory: Factory) -> None:
    created = await _instance(admin_web, session_factory)
    duplicate = admin_web.post(
        ADMIN, json={"name": "Home", "base_url": "http://paperless"}, headers=_csrf(admin_web)
    )
    assert (duplicate.status_code, duplicate.json()["detail"]) == (409, "name_taken")
    other = await _instance(admin_web, session_factory, name="Other")
    clash = admin_web.patch(
        f"{ADMIN}/{other['id']}", json={"name": "Home"}, headers=_csrf(admin_web)
    )
    assert (clash.status_code, clash.json()["detail"]) == (409, "name_taken")
    for url in ["ftp://paperless", "https://u:p@paperless", "http://paperless/?x=1", "paperless"]:
        bad = admin_web.post(ADMIN, json={"name": "Bad", "base_url": url}, headers=_csrf(admin_web))
        assert (bad.status_code, bad.json()["detail"]) == (422, "invalid_url"), url
    bad_patch = admin_web.patch(
        f"{ADMIN}/{created['id']}", json={"base_url": "javascript:x"}, headers=_csrf(admin_web)
    )
    assert bad_patch.status_code == 422
    assert (
        admin_web.post(
            ADMIN, json={"name": "\x00", "base_url": "http://p"}, headers=_csrf(admin_web)
        ).status_code
        == 422
    )
    missing = "/00000000-0000-7000-8000-000000000000"
    assert (
        admin_web.patch(f"{ADMIN}{missing}", json={}, headers=_csrf(admin_web)).status_code == 404
    )
    assert admin_web.delete(f"{ADMIN}{missing}", headers=_csrf(admin_web)).status_code == 404


async def test_admin_endpoints_need_the_admin_role_csrf_and_a_session(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    created = await _instance(admin_web, session_factory)
    assert admin_web.post(ADMIN, json={"name": "X", "base_url": "http://p"}).status_code == 403
    await _signed_in(web, session_factory)
    assert web.get(ADMIN).status_code == 403
    assert (
        web.post(ADMIN, json={"name": "X", "base_url": "http://p"}, headers=_csrf(web)).status_code
        == 403
    )
    assert web.delete(f"{ADMIN}/{created['id']}", headers=_csrf(web)).status_code == 403
    key = _create(admin_web)["key"]
    assert admin_web.get(ADMIN, headers={"Authorization": f"Bearer {key}"}).status_code == 401


# --- Users --------------------------------------------------------------------------------


async def test_connection_is_checked_and_stored_encrypted(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    paperless: FakePaperless,
    key_file: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    created = await _instance(admin_web, session_factory)
    user = await _signed_in(web, session_factory)
    overview = web.get(USER).json()
    assert overview["encryption_available"] is True
    assert overview["instances"][0]["connection"] is None

    response = _connect(web, created["id"], f"  {TOKEN}\n")
    assert response.status_code == 200, response.text
    info = response.json()
    assert (info["paperless_username"], info["paperless_version"], info["last_error"]) == (
        "alice",
        "3.5.1",
        None,
    )
    assert set(info) == {
        "paperless_username",
        "paperless_version",
        "checked_at",
        "last_error",
        "updated_at",
        "metadata",
    }
    request = paperless.requests[0]
    assert str(request.url) == "http://172.18.0.5:8000/api/profile/"
    assert request.headers["host"] == "paperless:8000"

    async with session_factory() as db:
        stored = await db.scalar(select(PaperlessConnection))
    assert stored is not None
    assert TOKEN.encode() not in stored.token_ciphertext
    box = read_key_file(key_file)
    assert stored.key_id == box.key_id
    assert (
        box.decrypt(
            stored.token_ciphertext, stored.key_id, associated_data(user.id, stored.instance_id)
        )
        == TOKEN
    )

    # The token appears nowhere else: responses, audit, logs.
    listed = web.get(USER).text
    events = await _events(session_factory, "paperless_connection.", created["id"])
    out = capsys.readouterr().out + capsys.readouterr().err
    for text_ in (listed, response.text, " ".join(str(e.details) for e in events), out):
        assert TOKEN not in text_
    assert [(e.action, e.outcome) for e in events] == [("paperless_connection.save", "success")]


async def test_rejected_token_is_not_stored(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    response = _connect(web, created["id"], "wrong-token-value")
    assert (response.status_code, response.json()) == (409, {"detail": "token_rejected"})
    assert "wrong-token-value" not in response.text
    assert web.get(USER).json()["instances"][0]["connection"] is None
    events = await _events(session_factory, "paperless_connection.", created["id"])
    assert [(e.outcome, e.details) for e in events] == [
        ("failure", {"error_code": "token_rejected"})
    ]


@pytest.mark.parametrize(
    ("setup", "status", "code"),
    [
        (lambda p: setattr(p, "version", "2.20.3"), 409, "unsupported_version"),
        (lambda p: setattr(p, "fail", httpx2.ConnectError("refused")), 502, "unreachable"),
        (lambda p: setattr(p, "fail", httpx2.ReadTimeout("slow")), 502, "timeout"),
    ],
)
async def test_check_failures(
    admin_web: TestClient,
    web: TestClient,
    session_factory: Factory,
    paperless: FakePaperless,
    setup: Any,
    status: int,
    code: str,
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    setup(paperless)
    response = _connect(web, created["id"])
    assert (response.status_code, response.json()["detail"]) == (status, code)


async def test_blocked_instance(
    admin_web: TestClient, web: TestClient, session_factory: Factory, paperless: FakePaperless
) -> None:
    created = await _instance(admin_web, session_factory, "http://10.9.9.9")
    await _signed_in(web, session_factory)
    response = _connect(web, created["id"])
    assert (response.status_code, response.json()["detail"]) == (409, "target_blocked")
    assert paperless.requests == []


async def test_recheck_replace_and_delete(
    admin_web: TestClient, web: TestClient, session_factory: Factory, paperless: FakePaperless
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    _connect(web, created["id"])
    check = f"{USER}/{created['id']}/connection/check"

    paperless.valid_tokens = {}  # the token was revoked in Paperless-ngx
    failed = web.post(check, headers=_csrf(web))
    assert (failed.status_code, failed.json()["last_error"]) == (200, "token_rejected")
    assert failed.json()["paperless_username"] == "alice"  # from the last successful check

    paperless.valid_tokens = {"new-token": "alice2"}
    replaced = _connect(web, created["id"], "new-token")
    assert replaced.json()["paperless_username"] == "alice2"
    ok = web.post(check, headers=_csrf(web))
    assert ok.json()["last_error"] is None

    assert web.delete(f"{USER}/{created['id']}/connection", headers=_csrf(web)).status_code == 204
    assert web.delete(f"{USER}/{created['id']}/connection", headers=_csrf(web)).status_code == 404
    assert web.post(check, headers=_csrf(web)).status_code == 404
    actions = [
        e.action for e in await _events(session_factory, "paperless_connection.", created["id"])
    ]
    assert actions == [
        "paperless_connection.save",
        "paperless_connection.check",
        "paperless_connection.save",
        "paperless_connection.check",
        "paperless_connection.delete",
    ]


async def test_unreadable_token_after_key_change(
    admin_web: TestClient, web: TestClient, session_factory: Factory, key_file: Path
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    _connect(web, created["id"])
    async with session_factory() as db:
        stored = await db.scalar(select(PaperlessConnection))
        assert stored is not None
        stored.key_id = "00000000"  # as if encrypted with another key
        await db.commit()
    response = web.post(f"{USER}/{created['id']}/connection/check", headers=_csrf(web))
    assert response.json()["last_error"] == "token_unreadable"


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_connections_are_private(
    admin_web: TestClient,
    web: TestClient,
    settings: Settings,
    clock: Clock,
    paperless: FakePaperless,
    session_factory: Factory,
    role: Role,
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    _connect(web, created["id"])
    with _make_client(settings, clock, paperless) as other:
        await _signed_in(other, session_factory, role=role)
        assert other.get(USER).json()["instances"][0]["connection"] is None
        assert (
            other.post(f"{USER}/{created['id']}/connection/check", headers=_csrf(other)).status_code
            == 404
        )
        assert (
            other.delete(f"{USER}/{created['id']}/connection", headers=_csrf(other)).status_code
            == 404
        )
    assert web.get(USER).json()["instances"][0]["connection"]["paperless_username"] == "alice"


async def test_user_endpoints_need_csrf_and_a_session(
    admin_web: TestClient, web: TestClient, session_factory: Factory
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    url = f"{USER}/{created['id']}/connection"
    assert web.put(url, json={"token": TOKEN}).status_code == 403
    assert web.delete(url).status_code == 403
    key = _create(web)["key"]
    assert web.get(USER, headers={"Authorization": f"Bearer {key}"}).status_code == 401
    missing = f"{USER}/00000000-0000-7000-8000-000000000000/connection"
    assert web.put(missing, json={"token": TOKEN}, headers=_csrf(web)).status_code == 404
    for token in ["", "with space", "x" * 257, "tab\there"]:
        assert web.put(url, json={"token": token}, headers=_csrf(web)).status_code == 422, token


async def test_checks_are_rate_limited(
    admin_web: TestClient, web: TestClient, session_factory: Factory, clock: Clock
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    for _ in range(5):
        _connect(web, created["id"], "guess")
    throttled = _connect(web, created["id"])
    assert throttled.status_code == 429
    assert int(throttled.headers["Retry-After"]) > 0
    check = web.post(f"{USER}/{created['id']}/connection/check", headers=_csrf(web))
    assert check.status_code in {404, 429}
    clock.now += timedelta(minutes=11)
    assert _connect(web, created["id"]).status_code == 200
    _connect(web, created["id"])
    _connect(web, created["id"])
    _connect(web, created["id"])
    _connect(web, created["id"])
    assert (
        web.post(f"{USER}/{created['id']}/connection/check", headers=_csrf(web)).status_code == 429
    )


async def test_without_key_file_tokens_cannot_be_saved(
    database_url: str,
    clock: Clock,
    paperless: FakePaperless,
    admin_web: TestClient,
    session_factory: Factory,
) -> None:
    created = await _instance(admin_web, session_factory)
    settings = Settings(database_url=database_url, outbound_allowed_private=("paperless",))
    with _make_client(settings, clock, paperless) as web:
        await _signed_in(web, session_factory)
        assert web.get(USER).json()["encryption_available"] is False
        response = _connect(web, created["id"])
        assert (response.status_code, response.json()["detail"]) == (503, "encryption_unavailable")
    assert paperless.requests == []


async def test_broken_key_file_disables_tokens(
    database_url: str,
    clock: Clock,
    paperless: FakePaperless,
    tmp_path: Path,
    session_factory: Factory,
) -> None:
    broken = tmp_path / "broken.key"
    broken.write_text("not a key")
    settings = Settings(database_url=database_url, secret_key_file=broken)
    with _make_client(settings, clock, paperless) as web:
        await _signed_in(web, session_factory)
        assert web.get(USER).json()["encryption_available"] is False


async def test_production_client_uses_the_settings(settings: Settings) -> None:
    client = get_outbound_client(settings)
    assert client.allowlist == Allowlist.parse(["paperless"])
    assert client.timeout_seconds == settings.outbound_timeout_seconds


async def test_user_without_ui_settings_permission(
    admin_web: TestClient, web: TestClient, session_factory: Factory, paperless: FakePaperless
) -> None:
    created = await _instance(admin_web, session_factory)
    await _signed_in(web, session_factory)
    paperless.ui_settings_status = 403
    response = _connect(web, created["id"])
    assert response.status_code == 200, response.text
    info = response.json()
    assert (info["paperless_username"], info["paperless_version"], info["last_error"]) == (
        None,
        "3.5.1",
        None,
    )
