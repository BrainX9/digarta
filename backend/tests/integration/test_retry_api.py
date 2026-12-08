"""Retrying a failed stage (#24, ADR-0003, FR-51)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings, get_settings
from digarta.documents import retry as retry_module
from digarta.documents.state import RETRYABLE_CODES, ErrorCode
from digarta.ingestion.models import Document
from digarta.jobs.worker import run_workers
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import UPLOAD, _client, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:  # workers use the wall clock
        yield client


async def _failed(
    web: TestClient,
    factory: Factory,
    engine: AsyncEngine,
    code: ErrorCode = ErrorCode.PROCESSING_INTERRUPTED,
    stage: str = "ocr",
) -> str:
    """An uploaded document whose processing failed (as the reconciler would record it)."""
    if not web.cookies:
        await _signed_in(web, factory)
    response = web.post(
        UPLOAD, files={"file": ("a.pdf", synthetic_pdf(), "application/pdf")}, headers=_csrf(web)
    )
    document_id: str = response.json()["id"]
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="FAILED", failed_stage=stage, error_code=code.value, attempt=1)
        )
    return document_id


def _retry(web: TestClient, document_id: str) -> Any:
    return web.post(f"{DOCS}/{document_id}/retry", headers=_csrf(web))


async def _jobs(engine: AsyncEngine, document_id: str) -> list[str]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT status FROM procrastinate_jobs WHERE args->>'document_id' = :id"),
            {"id": document_id},
        )
        return [row[0] for row in rows]


async def test_retry_restarts_processing(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _failed(web, session_factory, engine)
    listed = web.get(f"{DOCS}/{document_id}").json()
    assert (listed["attempt"], listed["retryable"], listed["error_code"]) == (
        1,
        True,
        "processing_interrupted",
    )
    response = _retry(web, document_id)
    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["state"], body["error_code"], body["failed_stage"], body["attempt"]) == (
        "OCR_PENDING",
        None,
        None,
        1,  # the counter is kept
    )
    assert body["retryable"] is False
    assert await _jobs(engine, document_id) == ["todo"]  # enqueued in the same transaction
    await run_workers(get_settings(), wait=False)
    assert web.get(f"{DOCS}/{document_id}").json()["state"] == "READY_FOR_ANALYSIS"
    async with session_factory() as db:
        event = await db.scalar(select(AuditEvent).where(AuditEvent.action == "document.retry"))
    assert event is not None
    assert event.details == {"stage": "ocr", "attempt": 2}


@pytest.mark.parametrize("code", list(ErrorCode))
async def test_retryable_codes(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, code: ErrorCode
) -> None:
    expected = code in {
        ErrorCode.PROCESSING_FAILED,
        ErrorCode.PROCESSING_TIMEOUT,
        ErrorCode.PROCESSING_INTERRUPTED,
        ErrorCode.PROCESSING_RESOURCE_LIMIT,
        ErrorCode.TOO_MANY_PAGES,
        ErrorCode.PAPERLESS_REJECTED,
        ErrorCode.PAPERLESS_UNAVAILABLE,
        ErrorCode.PAPERLESS_CONSUMPTION_FAILED,
        ErrorCode.EXPORT_STALLED,
        ErrorCode.NOT_CONNECTED,
        ErrorCode.TOKEN_UNREADABLE,
        # 0.7.0: a fixed default tag (permission, name) lets the retry succeed.
        ErrorCode.DEFAULT_TAG_FORBIDDEN,
        ErrorCode.DEFAULT_TAG_AMBIGUOUS,
        ErrorCode.DEFAULT_TAG_INVALID,
        ErrorCode.AI_UNAVAILABLE,
        ErrorCode.AI_TIMEOUT,
        ErrorCode.AI_REJECTED,
        ErrorCode.AI_INVALID_OUTPUT,
        ErrorCode.AI_OUTPUT_TRUNCATED,
    }
    assert (code in RETRYABLE_CODES) is expected
    document_id = await _failed(web, session_factory, engine, code)
    assert web.get(f"{DOCS}/{document_id}").json()["retryable"] is expected
    response = _retry(web, document_id)
    if expected:
        assert response.status_code == 202
    else:
        assert response.status_code == 409
        assert response.json() == {"detail": "not_retryable"}


async def test_the_ai_stage_returns_to_ready_for_analysis(
    web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _failed(web, session_factory, engine, ErrorCode.AI_TIMEOUT, stage="ai")
    assert web.get(f"{DOCS}/{document_id}").json()["retryable"] is True
    response = _retry(web, document_id)
    assert (response.status_code, response.json()["state"]) == (202, "READY_FOR_ANALYSIS")
    assert await _jobs(engine, document_id) == []  # the user starts the next suggestion


async def test_only_failed_documents(web: TestClient, session_factory: Factory) -> None:
    await _signed_in(web, session_factory)
    response = web.post(
        UPLOAD, files={"file": ("a.pdf", synthetic_pdf(), "application/pdf")}, headers=_csrf(web)
    )
    document_id = response.json()["id"]
    assert _retry(web, document_id).json() == {"detail": "not_failed"}


@pytest.mark.parametrize("error", ["stale", "enqueued"])
async def test_concurrent_change_is_a_conflict(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    error: str,
) -> None:
    from procrastinate.exceptions import AlreadyEnqueued
    from sqlalchemy.orm.exc import StaleDataError

    document_id = await _failed(web, session_factory, engine)

    async def failing(*_: Any, **__: Any) -> None:
        raise StaleDataError("changed") if error == "stale" else AlreadyEnqueued("waiting")

    monkeypatch.setattr(retry_module, "start_processing", failing)
    response = _retry(web, document_id)
    assert response.status_code == 409
    assert response.json() == {"detail": "conflict"}
    assert web.get(f"{DOCS}/{document_id}").json()["state"] == "FAILED"


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_other_users_get_404(
    settings: Settings,
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    role: Role,
) -> None:
    document_id = await _failed(web, session_factory, engine)
    with _client(settings, Clock(datetime.now(UTC))) as other:
        await _signed_in(other, session_factory, role=role)
        foreign = _retry(other, document_id)
        unknown = _retry(other, str(uuid.uuid4()))
        assert foreign.status_code == unknown.status_code == 404
    assert web.get(f"{DOCS}/{document_id}").json()["state"] == "FAILED"


async def test_csrf_and_api_keys(
    settings: Settings, web: TestClient, session_factory: Factory, engine: AsyncEngine
) -> None:
    document_id = await _failed(web, session_factory, engine)
    assert web.post(f"{DOCS}/{document_id}/retry").status_code == 403
    headers = {"Authorization": f"Bearer {_create(web)['key']}"}
    with _client(settings, Clock(datetime.now(UTC))) as bare:
        assert bare.post(f"{DOCS}/{document_id}/retry", headers=headers).status_code == 401


async def test_retries_count_against_the_rate_limit(
    database_url: str, session_factory: Factory, engine: AsyncEngine
) -> None:
    limited = Settings(database_url=database_url, upload_rate_limit=2)
    with _client(limited, Clock(datetime.now(UTC))) as web:
        document_id = await _failed(web, session_factory, engine)  # upload: attempt 1
        assert _retry(web, document_id).status_code == 202  # attempt 2
        response = _retry(web, document_id)
        assert response.status_code == 429
        assert int(response.headers["retry-after"]) > 0
