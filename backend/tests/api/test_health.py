from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine

from digarta.api import health
from digarta.core.config import Settings
from digarta.main import create_app


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


def test_healthz_does_not_touch_the_database(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_: object) -> None:
        raise AssertionError("healthz must not ping the database")

    monkeypatch.setattr(health, "ping", fail)
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_ok_when_database_reachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ok(engine: AsyncEngine, timeout_seconds: float) -> None:
        assert timeout_seconds == 2.0

    monkeypatch.setattr(health, "ping", ok)
    response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_503_without_details(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def down(*_: object) -> None:
        raise ConnectionError("password authentication failed for secret-host")

    monkeypatch.setattr(health, "ping", down)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    out = capsys.readouterr().out
    assert "ConnectionError" in out
    assert "secret-host" not in out


def test_readyz_503_against_unreachable_database(client: TestClient) -> None:
    # conftest points at localhost:1, where nothing listens
    response = client.get("/readyz")
    assert response.status_code == 503


def test_api_docs_disabled_by_default(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
    assert "/readyz" in client.app.openapi()["paths"]  # type: ignore[attr-defined]


def test_api_docs_can_be_enabled(settings: Settings) -> None:
    enabled = settings.model_copy(update={"enable_api_docs": True})
    with TestClient(create_app(enabled)) as test_client:
        assert test_client.get("/openapi.json").status_code == 200


def test_create_app_reads_settings_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIGARTA_DATABASE_URL", "postgresql+psycopg://u:p@localhost:1/x")
    app = create_app()
    assert app.state.settings.database_url.get_secret_value().endswith("/x")


def test_readyz_503_when_storage_is_not_writable(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    data_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def ok(*_: object) -> None:
        return None

    monkeypatch.setattr(health, "ping", ok)
    assert client.get("/readyz").status_code == 200
    (data_dir / "tmp").chmod(0o500)
    try:
        response = client.get("/readyz")
    finally:
        (data_dir / "tmp").chmod(0o750)
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "storage" in capsys.readouterr().out
