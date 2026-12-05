"""Personal API keys end to end against PostgreSQL: lifecycle, Bearer auth, scopes, IDOR."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Annotated

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.auth.api_keys import parse_prefix
from digarta.auth.dependencies import require_scope
from digarta.auth.models import ApiKey
from digarta.auth.principal import Principal, Scope
from digarta.auth.tokens import token_hash
from digarta.core.config import Settings
from digarta.core.deps import get_now
from digarta.main import create_app
from digarta.users.models import Role, User
from tests.integration.test_auth_api import Clock, _csrf, _login, _user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
KEYS = "/api/v1/api-keys"
PROBE = "/upload-probe"


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 2, 9, 0, tzinfo=UTC))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


def _make_client(settings: Settings, clock: Clock) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: clock.now

    # Stand-in for the upload endpoint (#14): the only way an API key is accepted.
    @app.post(PROBE)
    async def probe(
        principal: Annotated[Principal, Depends(require_scope(Scope.UPLOAD))],
    ) -> dict[str, str]:
        return {"user": principal.username, "via": principal.auth_method}

    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def web(settings: Settings, clock: Clock) -> Iterator[TestClient]:
    """Browser-like client; signs in per test."""
    with _make_client(settings, clock) as client:
        yield client


@pytest.fixture
def bare(settings: Settings, clock: Clock) -> Iterator[TestClient]:
    """Client without cookies, like Apple Shortcuts."""
    with _make_client(settings, clock) as client:
        yield client


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def _signed_in(web: TestClient, factory: Factory, role: Role = Role.USER) -> User:
    user = await _user(factory, role=role)
    assert _login(web, user.username) == 200
    return user


def _create(web: TestClient, name: str = "iPhone", **extra: object) -> dict[str, object]:
    response = web.post(KEYS, json={"name": name, **extra}, headers=_csrf(web))
    assert response.status_code == 201, response.text
    body: dict[str, object] = response.json()
    return body


async def _audit(factory: Factory, action: str, object_id: str) -> int:
    async with factory() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.action == action, AuditEvent.object_id == object_id)
        )
        return count or 0


async def test_key_is_shown_once_and_stored_hashed(
    web: TestClient, clock: Clock, session_factory: Factory
) -> None:
    user = await _signed_in(web, session_factory)
    created = _create(web)
    key = str(created["key"])
    assert parse_prefix(key) == created["prefix"]
    assert created["scopes"] == ["upload"]
    assert created["status"] == "active"
    assert created["expires_at"] == (clock.now + timedelta(days=365)).isoformat().replace(
        "+00:00", "Z"
    )

    listed = web.get(KEYS).json()
    assert [k["id"] for k in listed] == [created["id"]]
    assert "key" not in listed[0]

    async with session_factory() as db:
        record = await db.get_one(ApiKey, uuid.UUID(str(created["id"])))
        assert record.user_id == user.id
        assert record.key_hash == token_hash(key)
        stored = " ".join(str(v) for v in vars(record).values())
        assert key not in stored
        secret = key.split("_", 2)[2]  # the token itself may contain "_"
        assert secret not in stored
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "api_key.create", AuditEvent.object_id == str(record.id)
            )
        )
        assert event is not None
        assert event.actor_user_id == user.id
        assert event.details == {"key_prefix": record.prefix, "scope": "upload"}
        assert secret not in str(event.details)


async def test_key_without_expiry(web: TestClient, session_factory: Factory) -> None:
    await _signed_in(web, session_factory)
    assert _create(web, expires_in_days=None)["expires_at"] is None
    assert _create(web, expires_in_days=30)["expires_at"] is not None


@pytest.mark.parametrize(
    "body",
    [
        {"name": "   "},
        {"name": "x" * 65},
        {"name": "bad\nname"},
        {"name": "ok", "expires_in_days": 7},
        {"name": "ok", "expires_in_days": 0},
    ],
)
async def test_invalid_create_requests(
    web: TestClient, session_factory: Factory, body: dict[str, object]
) -> None:
    await _signed_in(web, session_factory)
    assert web.post(KEYS, json=body, headers=_csrf(web)).status_code == 422


async def test_name_is_trimmed(web: TestClient, session_factory: Factory) -> None:
    await _signed_in(web, session_factory)
    assert _create(web, name="  Shortcut  ")["name"] == "Shortcut"


async def test_bearer_key_authenticates_upload_scope(
    web: TestClient, bare: TestClient, clock: Clock, session_factory: Factory
) -> None:
    user = await _signed_in(web, session_factory)
    created = _create(web)
    response = bare.post(PROBE, headers=_bearer(str(created["key"])))
    assert response.status_code == 200
    assert response.json() == {"user": user.username, "via": "api_key"}
    assert web.get(KEYS).json()[0]["last_used_at"] is not None


async def test_last_used_is_written_at_most_once_a_minute(
    web: TestClient, bare: TestClient, clock: Clock, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    created = _create(web)
    key_id = uuid.UUID(str(created["id"]))

    async def last_used() -> datetime | None:
        async with session_factory() as db:
            return (await db.get_one(ApiKey, key_id)).last_used_at

    start = clock.now
    assert bare.post(PROBE, headers=_bearer(str(created["key"]))).status_code == 200
    assert await last_used() == start
    clock.advance(seconds=59)
    assert bare.post(PROBE, headers=_bearer(str(created["key"]))).status_code == 200
    assert await last_used() == start
    clock.advance(seconds=1)
    assert bare.post(PROBE, headers=_bearer(str(created["key"]))).status_code == 200
    assert await last_used() == clock.now


async def test_session_also_satisfies_scope_but_needs_csrf(
    web: TestClient, session_factory: Factory
) -> None:
    user = await _signed_in(web, session_factory)
    assert web.post(PROBE).status_code == 403
    response = web.post(PROBE, headers=_csrf(web))
    assert response.json() == {"user": user.username, "via": "session"}


async def test_api_key_cannot_reach_session_endpoints(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    created = _create(web)
    headers = _bearer(str(created["key"]))
    assert bare.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert bare.get(KEYS, headers=headers).status_code == 401
    assert bare.post(KEYS, json={"name": "more"}, headers=headers).status_code == 401
    assert bare.delete(f"{KEYS}/{created['id']}", headers=headers).status_code == 401


def test_without_credentials_the_challenge_is_bearer(bare: TestClient) -> None:
    response = bare.post(PROBE)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def _tamper_secret(key: str) -> str:
    head, secret = key.rsplit("_", 1)
    return f"{head}_{'A' if secret[0] != 'A' else 'B'}{secret[1:]}"


@pytest.mark.parametrize(
    "header",
    [
        "Bearer dgk_aaaaaaaaaaaa_" + "x" * 43,  # well-formed, unknown prefix
        "Bearer not-a-key",
        "Bearer ",
        "Bearer",
        "Basic dXNlcjpwYXNz",
        "",
    ],
)
def test_malformed_or_unknown_keys_are_rejected(bare: TestClient, header: str) -> None:
    response = bare.post(PROBE, headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid API key"}
    assert response.headers["www-authenticate"] == "Bearer"


async def test_wrong_secret_with_valid_prefix_is_rejected(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    key = str(_create(web)["key"])
    response = bare.post(PROBE, headers=_bearer(_tamper_secret(key)))
    assert response.status_code == 401
    assert response.json() == {"detail": "invalid API key"}


async def test_api_key_with_session_cookie_is_rejected_on_session_endpoints(
    web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    key = str(_create(web)["key"])
    assert web.get("/api/v1/auth/me").status_code == 200
    response = web.get("/api/v1/auth/me", headers=_bearer(key))
    assert response.status_code == 401
    assert response.json() == {"detail": "API keys are not accepted here"}
    assert web.get(KEYS, headers=_bearer(key)).status_code == 401


async def test_invalid_bearer_does_not_fall_back_to_session(
    web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    headers = {**_csrf(web), "Authorization": "Bearer not-a-key"}
    assert web.post(PROBE, headers=headers).status_code == 401


async def test_revoked_key_is_rejected_and_revocation_is_idempotent(
    web: TestClient, bare: TestClient, clock: Clock, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    created = _create(web)
    url = f"{KEYS}/{created['id']}"
    assert web.delete(url).status_code == 403  # CSRF required
    assert web.delete(url, headers=_csrf(web)).status_code == 204
    assert web.delete(url, headers=_csrf(web)).status_code == 204
    assert bare.post(PROBE, headers=_bearer(str(created["key"]))).status_code == 401
    [listed] = web.get(KEYS).json()
    assert listed["status"] == "revoked"
    assert listed["revoked_at"] is not None
    assert await _audit(session_factory, "api_key.revoke", str(created["id"])) == 1


async def test_expired_key_is_rejected(
    web: TestClient, bare: TestClient, clock: Clock, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    created = _create(web, expires_in_days=30)
    async with session_factory() as db:
        await db.execute(
            update(ApiKey)
            .where(ApiKey.id == uuid.UUID(str(created["id"])))
            .values(expires_at=clock.now + timedelta(seconds=1))
        )
        await db.commit()
    assert bare.post(PROBE, headers=_bearer(str(created["key"]))).status_code == 200
    clock.advance(seconds=1)
    assert bare.post(PROBE, headers=_bearer(str(created["key"]))).status_code == 401
    assert web.get(KEYS).json()[0]["status"] == "expired"


async def test_key_of_deactivated_user_is_rejected(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    user = await _signed_in(web, session_factory)
    key = str(_create(web)["key"])
    async with session_factory() as db:
        stored = await db.get_one(User, user.id)
        stored.is_active = False
        await db.commit()
    assert bare.post(PROBE, headers=_bearer(key)).status_code == 401


async def test_old_revoked_and_expired_keys_leave_the_list(
    web: TestClient, clock: Clock, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    revoked, expired, active = _create(web), _create(web), _create(web)
    async with session_factory() as db:
        old = clock.now - timedelta(days=31)
        recent = clock.now - timedelta(days=29)
        await db.execute(
            update(ApiKey).where(ApiKey.id == uuid.UUID(str(revoked["id"]))).values(revoked_at=old)
        )
        await db.execute(
            update(ApiKey)
            .where(ApiKey.id == uuid.UUID(str(expired["id"])))
            .values(expires_at=recent)
        )
        await db.commit()
    listed = {k["id"]: k["status"] for k in web.get(KEYS).json()}
    assert listed == {expired["id"]: "expired", active["id"]: "active"}


async def test_limit_counts_only_active_keys(
    database_url: str, clock: Clock, session_factory: Factory
) -> None:
    limited = Settings(database_url=database_url, api_keys_max_per_user=2)
    with _make_client(limited, clock) as web:
        await _signed_in(web, session_factory)
        first = _create(web)
        _create(web)
        response = web.post(KEYS, json={"name": "third"}, headers=_csrf(web))
        assert response.status_code == 409
        assert web.delete(f"{KEYS}/{first['id']}", headers=_csrf(web)).status_code == 204
        _create(web, name="third")


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_other_users_cannot_see_or_revoke_keys(
    settings: Settings,
    clock: Clock,
    web: TestClient,
    bare: TestClient,
    session_factory: Factory,
    role: Role,
) -> None:
    await _signed_in(web, session_factory)
    created = _create(web)
    with _make_client(settings, clock) as other:
        await _signed_in(other, session_factory, role=role)
        assert other.get(KEYS).json() == []
        response = other.delete(f"{KEYS}/{created['id']}", headers=_csrf(other))
        assert response.status_code == 404
        unknown = other.delete(f"{KEYS}/{uuid.uuid4()}", headers=_csrf(other))
        assert unknown.status_code == 404
        assert response.json() == unknown.json()  # no existence leak
    assert bare.post(PROBE, headers=_bearer(str(created["key"]))).status_code == 200
    assert await _audit(session_factory, "api_key.revoke", str(created["id"])) == 0


async def test_deleting_user_deletes_keys(web: TestClient, session_factory: Factory) -> None:
    user = await _signed_in(web, session_factory)
    _create(web)
    async with session_factory() as db:
        await db.delete(await db.get_one(User, user.id))
        await db.commit()
        remaining = await db.scalar(
            select(func.count()).select_from(ApiKey).where(ApiKey.user_id == user.id)
        )
    assert remaining == 0


async def test_rejected_key_is_logged_without_secret(
    web: TestClient, bare: TestClient, session_factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    await _signed_in(web, session_factory)
    key = _tamper_secret(str(_create(web)["key"]))
    capsys.readouterr()
    assert bare.post(PROBE, headers=_bearer(key)).status_code == 401
    output = capsys.readouterr().out
    assert "api_key.rejected" in output
    assert str(parse_prefix(key)) in output
    assert key.rsplit("_", 1)[1] not in output


@pytest.mark.parametrize("scopes", [["admin"], [], ["upload", "admin"]])
async def test_database_rejects_unknown_scopes(
    session_factory: Factory, clock: Clock, scopes: list[str]
) -> None:
    user = await _user(session_factory)
    async with session_factory() as db:
        db.add(
            ApiKey(
                user_id=user.id,
                name="raw",
                prefix=uuid.uuid4().hex[:12],
                key_hash="0" * 64,
                scopes=scopes,
                created_at=clock.now,
            )
        )
        with pytest.raises(IntegrityError, match="ck_api_keys_scopes_valid"):
            await db.commit()
