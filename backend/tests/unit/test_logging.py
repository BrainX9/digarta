import json
import logging

import pytest
import structlog
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient

from digarta.core.logging import REQUEST_ID_HEADER, RequestLoggingMiddleware, configure_logging


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.post("/echo")
    async def echo(payload: dict[str, str]) -> dict[str, str]:
        return payload

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    return app


def _lines(out: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def test_access_log_is_json_without_body_or_query(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    client = TestClient(_app())
    response = client.post(
        "/echo?token=supersecret", json={"text": "confidential document content"}
    )
    assert response.status_code == 200
    out = capsys.readouterr().out
    assert "confidential" not in out
    assert "supersecret" not in out
    [entry] = [e for e in _lines(out) if e.get("event") == "request"]
    assert entry["method"] == "POST"
    assert entry["path"] == "/echo"
    assert entry["status"] == 200
    assert entry["level"] == "info"
    assert entry["request_id"] == response.headers[REQUEST_ID_HEADER]
    assert isinstance(entry["duration_ms"], float)
    assert "timestamp" in entry


def test_valid_request_id_is_kept_invalid_is_replaced(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    client = TestClient(_app())
    kept = client.post("/echo", json={}, headers={REQUEST_ID_HEADER: "abc-12345678"})
    assert kept.headers[REQUEST_ID_HEADER] == "abc-12345678"
    replaced = client.post("/echo", json={}, headers={REQUEST_ID_HEADER: "bad\nid"})
    assert replaced.headers[REQUEST_ID_HEADER] != "bad\nid"
    assert len(replaced.headers[REQUEST_ID_HEADER]) == 32


def test_health_requests_log_only_at_debug(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    TestClient(_app()).get("/healthz")
    assert not [e for e in _lines(capsys.readouterr().out) if e.get("event") == "request"]
    configure_logging("DEBUG")
    TestClient(_app()).get("/healthz")
    [entry] = [e for e in _lines(capsys.readouterr().out) if e.get("event") == "request"]
    assert entry["level"] == "debug"


def test_unhandled_error_is_logged_as_500(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    client = TestClient(_app(), raise_server_exceptions=False)
    assert client.get("/boom").status_code == 500
    entries = [e for e in _lines(capsys.readouterr().out) if e.get("event") == "request"]
    assert entries[-1]["status"] == 500


def test_stdlib_logs_are_json(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    logging.getLogger("some.library").warning("hello %s", "world")
    [entry] = _lines(capsys.readouterr().out)
    assert entry["event"] == "hello world"
    assert entry["level"] == "warning"
    structlog.reset_defaults()


def test_uvicorn_messages_become_json(capsys: pytest.CaptureFixture[str]) -> None:
    uvicorn_error = logging.getLogger("uvicorn.error")
    uvicorn_error.addHandler(logging.StreamHandler())
    uvicorn_error.propagate = False
    configure_logging("INFO")
    uvicorn_error.info("Application startup complete.")
    [entry] = _lines(capsys.readouterr().out)
    assert entry["event"] == "Application startup complete."
    assert logging.getLogger("uvicorn.access").disabled


def test_http_client_urls_are_not_logged_at_info() -> None:
    configure_logging("DEBUG")
    assert logging.getLogger("httpx").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("httpx2").getEffectiveLevel() == logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() == logging.WARNING


def test_non_http_scopes_pass_through() -> None:
    configure_logging("INFO")
    app = _app()

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    with TestClient(app).websocket_connect("/ws") as connection:
        assert connection.receive_text() == "hi"
