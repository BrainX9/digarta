import io
from pathlib import Path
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


def test_healthcheck_worker_without_heartbeat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    assert cli.main(["healthcheck", "worker"]) == 1


def test_healthcheck_app_honours_listen_port(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setenv("DIGARTA_LISTEN_PORT", "9123")

    def urlopen(url: str, timeout: float) -> _Response:
        seen.append(url)
        return _Response(200)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    assert cli.main(["healthcheck", "app"]) == 0
    assert seen == ["http://127.0.0.1:9123/healthz"]


@pytest.mark.usefixtures("env")
@pytest.mark.parametrize("command", ["serve", "worker"])
def test_start_fails_clearly_without_writable_storage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    readonly = tmp_path / "readonly"
    readonly.mkdir()
    readonly.chmod(0o500)
    monkeypatch.setenv("DIGARTA_DATA_DIR", str(readonly / "data"))
    started: list[str] = []
    monkeypatch.setattr(cli, "_migrate", lambda: started.append("migrate"))
    monkeypatch.setattr("uvicorn.run", lambda *_, **__: started.append("uvicorn"))
    monkeypatch.setattr("digarta.jobs.worker.run_workers", lambda *_: started.append("worker"))
    try:
        assert cli.main([command]) == 1
    finally:
        readonly.chmod(0o700)
    assert started == []
    assert "is not writable" in capsys.readouterr().err


@pytest.mark.usefixtures("env")
@pytest.mark.parametrize("command", ["serve", "worker"])
def test_start_fails_clearly_with_a_broken_key_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    key = tmp_path / "digarta.key"
    key.write_text("not a key")
    monkeypatch.setenv("DIGARTA_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DIGARTA_SECRET_KEY_FILE", str(key))
    started: list[str] = []
    monkeypatch.setattr(cli, "_migrate", lambda: started.append("migrate"))
    monkeypatch.setattr("uvicorn.run", lambda *_, **__: started.append("uvicorn"))
    monkeypatch.setattr("digarta.jobs.worker.run_workers", lambda *_: started.append("worker"))
    assert cli.main([command]) == 1
    assert started == []
    assert "does not contain Base64" in capsys.readouterr().err


def test_generate_key(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    from digarta.core.crypto import read_key_file

    assert cli.main(["generate-key"]) == 0
    key = tmp_path / "digarta.key"
    key.write_text(capsys.readouterr().out)
    assert len(read_key_file(key).key_id) == 8
