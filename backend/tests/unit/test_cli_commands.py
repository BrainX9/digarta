import io
from typing import Any

import pytest

from digarta import cli


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIGARTA_DATABASE_URL", "postgresql+psycopg://u:p@localhost:1/x")


@pytest.mark.usefixtures("env")
@pytest.mark.parametrize("auto_migrate", ["true", "false"])
def test_serve_runs_hardened_uvicorn(monkeypatch: pytest.MonkeyPatch, auto_migrate: str) -> None:
    calls: dict[str, Any] = {}
    monkeypatch.setenv("DIGARTA_AUTO_MIGRATE", auto_migrate)
    monkeypatch.setattr(cli, "_migrate", lambda: calls.setdefault("migrated", True))
    monkeypatch.setattr("uvicorn.run", lambda app, **kwargs: calls.update(app=app, **kwargs))
    assert cli.main(["serve"]) == 0
    assert calls.get("migrated", False) is (auto_migrate == "true")
    assert calls["host"] == "0.0.0.0"  # noqa: S104 - container default
    assert calls["port"] == 8000
    assert calls["proxy_headers"] is False
    assert calls["server_header"] is False
    assert calls["access_log"] is False
    assert calls["log_config"] is None


class _Response(io.BytesIO):
    def __init__(self, status: int) -> None:
        super().__init__(b"{}")
        self.status = status


@pytest.mark.usefixtures("env")
@pytest.mark.parametrize(("status", "expected"), [(200, 0), (503, 1)])
def test_healthcheck_app(monkeypatch: pytest.MonkeyPatch, status: int, expected: int) -> None:
    seen: list[str] = []

    def urlopen(url: str, timeout: float) -> _Response:
        seen.append(url)
        return _Response(status)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert cli.main(["healthcheck", "app"]) == expected
    assert seen == ["http://127.0.0.1:8000/healthz"]


@pytest.mark.usefixtures("env")
def test_healthcheck_app_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(url: str, timeout: float) -> _Response:
        raise ConnectionRefusedError

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    assert cli.main(["healthcheck", "app"]) == 1


@pytest.mark.usefixtures("env")
def test_healthcheck_worker_without_database() -> None:
    assert cli.main(["healthcheck", "worker"]) == 1  # nothing listens on port 1


def test_healthcheck_app_honours_listen_port(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setenv("DIGARTA_LISTEN_PORT", "9123")

    def urlopen(url: str, timeout: float) -> _Response:
        seen.append(url)
        return _Response(200)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert cli.main(["healthcheck", "app"]) == 0
    assert seen == ["http://127.0.0.1:9123/healthz"]
