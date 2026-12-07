"""Authentication end to end against PostgreSQL: login, sessions, CSRF, throttling, roles."""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.auth.dependencies import AdminPrincipal
from digarta.auth.models import Session
from digarta.auth.passwords import hash_password, verify_password
from digarta.core.config import Environment, Settings
from digarta.core.deps import get_now
from digarta.main import create_app
from digarta.users.models import Role, User

pytestmark = pytest.mark.integration

PASSWORD = "correct horse battery staple"
SESSION_COOKIE = "__Host-digarta_session"
CSRF_COOKIE = "__Host-digarta_csrf"
Factory = async_sessionmaker[AsyncSession]


@dataclass
class Clock:
    now: datetime

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 1, 9, 0, tzinfo=UTC))


@pytest.fixture
async def _clean_throttle(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM login_throttle"))


def _make_client(settings: Settings, clock: Clock) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: clock.now

    @app.get("/admin-probe")
    async def admin_probe(principal: AdminPrincipal) -> dict[str, str]:
        return {"admin": principal.username}

    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)  # production defaults, secure cookies


@pytest.fixture
def client(settings: Settings, clock: Clock, _clean_throttle: None) -> Iterator[TestClient]:
    with _make_client(settings, clock) as test_client:
        yield test_client


async def _user(
    factory: Factory,
    *,
    role: Role = Role.USER,
    active: bool = True,
    password_hash: str | None = None,
) -> User:
    async with factory() as db:
        user = User(
            username=f"User-{uuid.uuid4().hex[:10]}",
            password_hash=password_hash or hash_password(PASSWORD),
            role=role.value,
            is_active=active,
        )
        db.add(user)
        await db.commit()
        return user


def _login(client: TestClient, username: str, password: str = PASSWORD) -> int:
    return client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    ).status_code


def _csrf(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies[CSRF_COOKIE]}


async def test_login_sets_hardened_cookies(client: TestClient, session_factory: Factory) -> None:
    user = await _user(session_factory)
    response = client.post(
        "/api/v1/auth/login", json={"username": user.username.lower(), "password": PASSWORD}
    )
    assert response.status_code == 200
    assert response.json() == {
        "id": str(user.id),
        "username": user.username,
        "display_name": "",
        "role": "user",
        "automation_allowed": False,  # 0.7.0: off unless an admin allows it
    }
    cookies = {c.split("=", 1)[0]: c.lower() for c in response.headers.get_list("set-cookie")}
    session_cookie, csrf_cookie = cookies[SESSION_COOKIE], cookies[CSRF_COOKIE]
    for cookie in (session_cookie, csrf_cookie):
        assert "secure" in cookie
        assert "samesite=lax" in cookie
        assert "path=/" in cookie
        assert "domain" not in cookie
    assert "httponly" in session_cookie
    assert "httponly" not in csrf_cookie
    assert client.get("/api/v1/auth/me").json()["username"] == user.username


async def test_session_token_is_stored_hashed(client: TestClient, session_factory: Factory) -> None:
    user = await _user(session_factory)
    _login(client, user.username)
    token = client.cookies[SESSION_COOKIE]
    async with session_factory() as db:
        ids = list(await db.scalars(select(Session.id).where(Session.user_id == user.id)))
    assert len(ids) == 1
    assert token not in ids


async def test_wrong_password_unknown_and_inactive_users_look_the_same(
    client: TestClient, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    inactive = await _user(session_factory, active=False)
    bodies = [
        client.post("/api/v1/auth/login", json={"username": u, "password": p})
        for u, p in (
            (user.username, "wrong password!!"),
            ("nobody-here", PASSWORD),
            (inactive.username, PASSWORD),
        )
    ]
    assert {r.status_code for r in bodies} == {401}
    assert len({r.text for r in bodies}) == 1
    assert SESSION_COOKIE not in client.cookies
    async with session_factory() as db:
        reasons = list(
            await db.scalars(
                select(AuditEvent.details["reason"].astext).where(
                    AuditEvent.actor_user_id.in_([user.id, inactive.id]),
                    AuditEvent.action == "auth.login.failed",
                )
            )
        )
    assert sorted(reasons) == ["inactive", "invalid_credentials"]


async def test_overlong_password_rejected_before_hashing(client: TestClient) -> None:
    response = client.post("/api/v1/auth/login", json={"username": "x", "password": "p" * 1025})
    assert response.status_code == 422


def test_me_requires_authentication(client: TestClient) -> None:
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 401
    client.cookies.set(SESSION_COOKIE, "forged-token")
    assert client.get("/api/v1/auth/me").status_code == 401


async def test_login_rotates_session(
    settings: Settings, clock: Clock, client: TestClient, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    _login(client, user.username)
    old_token = client.cookies[SESSION_COOKIE]
    _login(client, user.username)
    assert client.cookies[SESSION_COOKIE] != old_token
    with _make_client(settings, clock) as other:
        other.cookies.set(SESSION_COOKIE, client.cookies[SESSION_COOKIE])
        assert other.get("/api/v1/auth/me").status_code == 200  # cookie transport works
        other.cookies.set(SESSION_COOKIE, old_token)
        assert other.get("/api/v1/auth/me").status_code == 401
    async with session_factory() as db:
        count = await db.scalar(select(func.count()).where(Session.user_id == user.id))
    assert count == 1


async def test_idle_timeout(client: TestClient, clock: Clock, session_factory: Factory) -> None:
    user = await _user(session_factory)
    _login(client, user.username)
    clock.advance(minutes=60)
    assert client.get("/api/v1/auth/me").status_code == 200  # activity extends the idle window
    clock.advance(minutes=119)
    assert client.get("/api/v1/auth/me").status_code == 200
    clock.advance(minutes=120)
    assert client.get("/api/v1/auth/me").status_code == 401
    async with session_factory() as db:
        assert await db.scalar(select(func.count()).where(Session.user_id == user.id)) == 0


async def test_absolute_timeout(client: TestClient, clock: Clock, session_factory: Factory) -> None:
    user = await _user(session_factory)
    _login(client, user.username)
    for _ in range(14):  # active every 100 minutes, 23 h 20 min in total
        clock.advance(minutes=100)
        assert client.get("/api/v1/auth/me").status_code == 200
    clock.advance(minutes=40)
    assert client.get("/api/v1/auth/me").status_code == 401


async def test_session_ends_when_user_is_deactivated(
    client: TestClient, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    _login(client, user.username)
    async with session_factory() as db:
        stored = await db.get_one(User, user.id)
        stored.is_active = False
        await db.commit()
    assert client.get("/api/v1/auth/me").status_code == 401


async def test_logout_requires_csrf_and_invalidates_session(
    client: TestClient, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    _login(client, user.username)
    assert client.post("/api/v1/auth/logout").status_code == 403
    assert client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    token = client.cookies[SESSION_COOKIE]
    response = client.post("/api/v1/auth/logout", headers=_csrf(client))
    assert response.status_code == 204
    assert SESSION_COOKIE not in client.cookies
    client.cookies.set(SESSION_COOKIE, token)
    assert client.get("/api/v1/auth/me").status_code == 401


async def test_csrf_token_of_another_session_is_rejected(
    settings: Settings, clock: Clock, client: TestClient, session_factory: Factory
) -> None:
    first, second = await _user(session_factory), await _user(session_factory)
    _login(client, first.username)
    with _make_client(settings, clock) as other:
        _login(other, second.username)
        foreign = _csrf(other)
    assert client.post("/api/v1/auth/logout", headers=foreign).status_code == 403


async def test_user_lockout_after_five_failures(
    client: TestClient, clock: Clock, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    for _ in range(5):
        assert _login(client, user.username, "wrong password!!") == 401
    response = client.post(
        "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
    )
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "900"
    clock.advance(minutes=15)
    assert _login(client, user.username) == 200


async def test_failures_outside_the_window_do_not_add_up(
    client: TestClient, clock: Clock, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    for _ in range(4):
        _login(client, user.username, "wrong password!!")
    clock.advance(minutes=16)
    for _ in range(4):
        assert _login(client, user.username, "wrong password!!") == 401
    assert _login(client, user.username) == 200


async def test_successful_login_resets_user_counter(
    client: TestClient, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    for _ in range(4):
        _login(client, user.username, "wrong password!!")
    assert _login(client, user.username) == 200
    for _ in range(4):
        assert _login(client, user.username, "wrong password!!") == 401


async def test_ip_lockout_after_twenty_failures(
    client: TestClient, session_factory: Factory
) -> None:
    user = await _user(session_factory)
    for attempt in range(20):
        assert _login(client, f"guess-{attempt}", "wrong password!!") == 401
    assert _login(client, user.username) == 429
    async with session_factory() as db:
        throttled = await db.scalar(
            select(func.count()).where(AuditEvent.action == "auth.login.throttled")
        )
    assert (throttled or 0) >= 1


async def test_admin_role_required(client: TestClient, session_factory: Factory) -> None:
    user = await _user(session_factory)
    admin = await _user(session_factory, role=Role.ADMIN)
    assert client.get("/admin-probe").status_code == 401
    _login(client, user.username)
    assert client.get("/admin-probe").status_code == 403
    _login(client, admin.username)
    assert client.get("/admin-probe").json() == {"admin": admin.username}


async def test_rehash_on_login_when_parameters_changed(
    client: TestClient, session_factory: Factory
) -> None:
    old_hash = PasswordHasher(time_cost=2, memory_cost=2048, parallelism=1).hash(PASSWORD)
    user = await _user(session_factory, password_hash=old_hash)
    assert _login(client, user.username) == 200
    async with session_factory() as db:
        stored = await db.scalar(select(User.password_hash).where(User.id == user.id))
    assert stored != old_hash
    assert verify_password(stored, PASSWORD)


async def test_audit_and_logs_contain_no_secrets(
    client: TestClient, session_factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    user = await _user(session_factory)
    _login(client, user.username)
    _login(client, user.username, "Wrong-Secret-Value")
    out = capsys.readouterr().out
    async with session_factory() as db:
        events = list(
            await db.scalars(select(AuditEvent).where(AuditEvent.actor_user_id == user.id))
        )
    assert {e.action for e in events} == {"auth.login.succeeded", "auth.login.failed"}
    stored = " ".join(str(e.details) for e in events) + out
    for secret in (PASSWORD, "Wrong-Secret-Value", client.cookies[SESSION_COOKIE]):
        assert secret not in stored


@pytest.mark.usefixtures("_clean_throttle")
async def test_insecure_cookie_names_for_local_development(
    database_url: str, clock: Clock, session_factory: Factory
) -> None:
    dev = Settings(
        database_url=database_url, environment=Environment.DEVELOPMENT, cookie_secure=False
    )
    user = await _user(session_factory)
    with _make_client(dev, clock) as client:
        response = client.post(
            "/api/v1/auth/login", json={"username": user.username, "password": PASSWORD}
        )
        cookies = response.headers.get_list("set-cookie")
        assert any(c.startswith("digarta_session=") and "secure" not in c.lower() for c in cookies)
        assert client.get("/api/v1/auth/me").status_code == 200
