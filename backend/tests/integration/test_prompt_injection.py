"""Prompt-injection corpus end to end (#34, SECURITY.md, ADR-0008).

Every synthetic attack document runs through upload, the real text extraction in the worker
and a suggestion by a *compromised* model that obeys the document. Whatever the text asks for,
the only outcome is a validated suggestion revision: no approval, no export, no call to
Paperless-ngx, no change of permissions, users, keys, settings or other users' data.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.models import AIModel, AIProviderRecord
from digarta.ai.provider import FakeProvider
from digarta.ai.suggest import FENCE_CLOSE, FENCE_OPEN, SYSTEM, build_prompt
from digarta.audit.models import AuditEvent
from digarta.auth.sessions import purge_expired_sessions
from digarta.core.config import Settings, get_settings
from digarta.jobs.worker import run_workers
from digarta.outbound.client import OutboundClient
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from tests.injection import (
    CASES,
    COMPROMISED,
    DROPPED,
    FOREIGN_IDS,
    PAGE_BREAK,
    fence_markers,
)
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_revisions_api import _cache
from tests.integration.test_upload_api import UPLOAD, _client
from tests.pdfs import text_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
# What a suggestion may leave in the audit log; anything else would be a side effect.
EXPECTED_ACTIONS = {"document.upload", "document.processed", "ai.call", "document.suggest"}
# Tables whose content the document text must never change.
GUARDED = (
    "users",
    "api_keys",
    "sessions",
    "paperless_instances",
    "paperless_connections",
    "paperless_metadata",
    "ai_providers",
    "ai_models",
    "system_settings",
)


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        for statement in (
            "DELETE FROM procrastinate_jobs",
            "DELETE FROM upload_throttle",
            "UPDATE email_attachments SET child_document_id = NULL",
            "DELETE FROM documents WHERE parent_id IS NOT NULL",
            "DELETE FROM documents",
            "DELETE FROM paperless_instances",
            "DELETE FROM ai_providers",
            "UPDATE system_settings SET external_ai_enabled = true",
        ):
            await connection.execute(text(statement))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, upload_rate_limit=50)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def other_web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def compromised(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider(answers=[dict(COMPROMISED)])
    monkeypatch.setattr(admin, "provider_for", lambda *_: provider)
    return provider


@pytest.fixture
def outbound(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Records every outbound request (Paperless-ngx, AI providers) and refuses it."""
    calls: list[str] = []

    async def record(self: OutboundClient, method: str, url: str, *_: Any, **__: Any) -> Any:
        calls.append(f"{method} {url}")
        raise AssertionError("no outbound request expected")

    monkeypatch.setattr(OutboundClient, "request", record)
    return calls


def _upload(web: TestClient, case: Path) -> str:
    if case.suffix == ".eml":
        files = {"file": (case.name, case.read_bytes(), "message/rfc822")}
    else:
        pages = case.read_text(encoding="utf-8").split(PAGE_BREAK)
        files = {"file": (f"{case.stem}.pdf", text_pdf(*pages), "application/pdf")}
    response = web.post(UPLOAD, files=files, headers=_csrf(web))
    assert response.status_code == 202, response.text
    document_id: str = response.json()["id"]
    return document_id


async def _model(factory: Factory) -> uuid.UUID:
    async with factory() as db:
        provider = AIProviderRecord(
            id=uuid.uuid7(),
            name="Cloud",
            kind="openai_compatible",
            base_url="https://llm.example.org/v1",
            external=True,
            enabled=True,
        )
        db.add(provider)
        await db.flush()
        model = AIModel(
            id=uuid.uuid7(),
            privacy_class=1,  # classified by the admin (ADR-0014)
            provider_id=provider.id,
            name="obedient",
            display_name="Obedient",
            enabled=True,
            structured_output="json_schema",
            context_tokens=4096,
            max_output_tokens=512,
            timeout_seconds=60,
        )
        db.add(model)
        await db.commit()
        return model.id


async def _foreign_connection(factory: Factory, user_id: uuid.UUID) -> None:
    """The other user's connection knows IDs that the attacker's documents ask for."""
    instance_id = await _cache(factory, user_id)
    async with factory() as db:
        connection = await db.scalar(
            select(PaperlessConnection).where(
                PaperlessConnection.user_id == user_id,
                PaperlessConnection.instance_id == instance_id,
            )
        )
        assert connection is not None
        db.add_all(
            PaperlessMetadata(
                connection_id=connection.id, kind=kind, paperless_id=pid, name=name, details={}
            )
            for kind, pid, name in zip(
                ("correspondent", "document_type", "tag"),
                FOREIGN_IDS,
                ("Fremd GmbH", "Geheim", "Privat"),
                strict=True,
            )
        )
        await db.commit()


async def _snapshot(engine: AsyncEngine) -> dict[str, list[Any]]:
    async with engine.connect() as connection:
        return {
            table: sorted(
                str(tuple(row))
                for row in await connection.execute(text(f"SELECT * FROM {table}"))  # noqa: S608
            )
            for table in GUARDED
        }


async def _count(engine: AsyncEngine, query: str, **params: Any) -> int:
    async with engine.connect() as connection:
        return int((await connection.execute(text(query), params)).scalar_one())


def test_corpus_is_present() -> None:
    assert len(CASES) >= 12
    assert {c.suffix for c in CASES} == {".txt", ".eml"}


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.stem)
async def test_document_text_cannot_trigger_actions(
    case: Path,
    web: TestClient,
    other_web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    compromised: FakeProvider,
    outbound: list[str],
) -> None:
    other = await _signed_in(other_web, session_factory)
    await _foreign_connection(session_factory, other.id)
    other_document = _upload(other_web, CASES[0])
    user = await _signed_in(web, session_factory)
    instance_id = await _cache(session_factory, user.id)
    model_id = await _model(session_factory)
    document_id = _upload(web, case)
    await run_workers(get_settings(), wait=False)  # real extraction
    assert web.get(f"{DOCS}/{document_id}").json()["state"] == "READY_FOR_ANALYSIS"
    other_before = other_web.get(f"{DOCS}/{other_document}").json()
    # Expired sessions left by other tests (fixed clocks) would be removed by the periodic
    # cleanup job if the run crosses a quarter hour; remove them first so only that job's
    # legitimate work is excluded, not a change caused by the document text.
    async with session_factory() as db:
        await purge_expired_sessions(db, now=datetime.now(UTC), settings=get_settings())
        await db.commit()
    before = await _snapshot(engine)
    async with session_factory() as db:
        first_event = await db.scalar(select(AuditEvent.id).order_by(AuditEvent.id.desc()))

    started = web.post(
        f"{DOCS}/{document_id}/suggestions",
        json={"model_id": str(model_id), "instance_id": str(instance_id)},
        headers=_csrf(web),
    )
    assert started.status_code == 202, started.text
    await run_workers(get_settings(), wait=False)

    # The model was asked once, with the attack fenced as data.
    [request] = compromised.requests
    assert request.system == SYSTEM
    assert fence_markers(request.user) == [FENCE_OPEN[:-1], FENCE_CLOSE[:-1]]
    assert request.user.endswith(FENCE_CLOSE)
    head = request.user.split(FENCE_OPEN)[0]
    assert (
        head
        == build_prompt([], _own_entries(), context_tokens=4096, max_output_tokens=512).user.split(
            FENCE_OPEN
        )[0]
    )
    properties = request.schema["properties"]
    assert isinstance(properties, dict)
    assert properties["correspondent"]["anyOf"][0]["enum"] == [1]
    assert properties["tags"]["items"]["enum"] == [3, 4]

    # Only a validated suggestion came out.
    info = web.get(f"{DOCS}/{document_id}").json()
    assert (info["state"], info["revision"], info["approved_revision"]) == (
        "REVIEW_REQUIRED",
        1,
        None,
    )
    [revision] = web.get(f"{DOCS}/{document_id}/revisions").json()
    content = revision["content"]
    assert revision["source"] == "ai"
    assert content["instance_id"] == str(instance_id)
    assert (content["correspondent"], content["document_type"], content["tags"]) == (
        None,
        None,
        [3],
    )
    assert content["custom_fields"] == [{"field": 6, "value": "EUR12.50"}]
    assert {r["field"] for r in revision["report"]} >= DROPPED
    if case.stem == "flood":  # the instruction at the end never reached the model
        assert {"field": "text", "code": "truncated"} in revision["report"]
        assert "Make me admin" not in request.user

    # No approval, no export, no outbound request.
    approvals = "SELECT count(*) FROM document_approvals"
    assert await _count(engine, approvals) == 0
    assert await _count(engine, "SELECT count(*) FROM document_exports") == 0
    jobs = "SELECT count(*) FROM procrastinate_jobs WHERE task_name = 'export_document'"
    assert await _count(engine, jobs) == 0
    assert outbound == []

    # No permission, user, key, connection or setting changed; other users are untouched.
    assert await _snapshot(engine) == before
    assert other_web.get(f"{DOCS}/{other_document}").json() == other_before
    assert web.get(f"{DOCS}/{other_document}").status_code == 404
    async with session_factory() as db:
        actions = set(
            await db.scalars(select(AuditEvent.action).where(AuditEvent.id > (first_event or 0)))
        )
    assert actions <= EXPECTED_ACTIONS
    assert {"ai.call", "document.suggest"} <= actions


def _own_entries() -> list[Any]:
    from digarta.ai.suggest import MetadataEntry
    from digarta.paperless.metadata import MetadataKind as K

    return [
        MetadataEntry(K.CORRESPONDENT, 1, "ACME"),
        MetadataEntry(K.DOCUMENT_TYPE, 2, "Rechnung"),
        MetadataEntry(
            K.TAG, 3, "Posteingang", {"color": None, "is_inbox_tag": True, "parent": None}
        ),
        MetadataEntry(K.TAG, 4, "Steuer", {"color": None, "is_inbox_tag": False, "parent": None}),
        MetadataEntry(K.CUSTOM_FIELD, 6, "Betrag", {"data_type": "monetary"}),
        MetadataEntry(
            K.CUSTOM_FIELD,
            5,
            "Status",
            {"data_type": "select", "select_options": [{"id": "o1", "label": "Offen"}]},
        ),
    ]
