"""The metadata chat (#35, FR-35, ADR-0008) against PostgreSQL."""

import json
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.models import AIProviderRecord
from digarta.ai.provider import (
    AIError,
    AIErrorCode,
    FakeProvider,
    StructuredRequest,
    StructuredResult,
)
from digarta.audit.models import AuditEvent
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.documents import chat
from digarta.documents.models import DocumentChatLock, DocumentChatMessage
from digarta.ingestion.models import Document
from digarta.invoices.models import InvoiceSettings
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.paperless.models import PaperlessMetadata
from digarta.users.models import Role
from tests.injection import COMPROMISED, DROPPED
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_revisions_api import _cache
from tests.integration.test_suggestions import HOSTILE, _model, _ready
from tests.integration.test_upload_api import _client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
ANSWER = {
    "reply": 'Erledigt: "Musterbank" ist der Korrespondent.',
    "metadata": {
        "title": "Rechnung Musterbank",
        "created": "2026-11-30",
        "correspondent": 1,
        "document_type": None,
        "tags": [3, 999],
        "custom_fields": {"6": "EUR12.50"},
    },
}


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        for statement in (
            "DELETE FROM procrastinate_jobs",
            "DELETE FROM upload_throttle",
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
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(admin, "provider_for", lambda *_: provider)
    return provider


def _send(
    web: TestClient, document_id: str, model_id: uuid.UUID, message: str, **extra: Any
) -> Any:
    return web.post(
        f"{DOCS}/{document_id}/chat",
        json={"model_id": str(model_id), "message": message, **extra},
        headers=_csrf(web),
    )


def _events(response: Any) -> list[tuple[str, Any]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    events = []
    for block in response.text.strip().split("\n\n"):
        name, data = block.split("\n")
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def _apply(web: TestClient, document_id: str, message_id: str) -> Any:
    return web.post(f"{DOCS}/{document_id}/chat/{message_id}/apply", headers=_csrf(web))


async def _count(engine: AsyncEngine, query: str, **params: object) -> int:
    async with engine.connect() as connection:
        return int((await connection.execute(text(query), params)).scalar_one())


async def test_chat_streams_a_proposal_and_apply_makes_a_revision(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [dict(ANSWER)]
    response = _send(web, document_id, model_id, "Korrespondent ist die Musterbank")
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["cache-control"] == "no-store"
    events = _events(response)
    assert events[0][0] == "message"
    assert events[0][1]["role"] == "user"
    deltas = [data["text"] for name, data in events if name == "delta"]
    assert len(deltas) > 3  # streamed in pieces
    assert "".join(deltas) == ANSWER["reply"]
    name, answer = events[-1]
    assert name == "done"
    assert answer["role"] == "assistant"
    assert answer["content"] == ANSWER["reply"]
    assert answer["base_revision"] == 0
    assert answer["proposal"] == {
        "title": "Rechnung Musterbank",
        "created": "2026-11-30",
        "correspondent": 1,
        "tags": [3],
        "custom_fields": {"6": "EUR12.50"},
    }
    assert answer["report"] == [{"field": "tags[1]", "code": "unknown_tag"}]
    assert answer["ai_external"] is False

    # The prompt: document fenced as data in the first message, the owner's message last.
    [request] = fake.requests
    assert request.user == "Korrespondent ist die Musterbank"
    context = request.history[0].content
    assert "Current metadata:" in context
    assert context.endswith("</document>")
    assert HOSTILE.splitlines()[1] in context
    assert request.schema["required"] == ["reply", "metadata"]

    # Nothing changed yet: no revision, no state change, no approval.
    info = web.get(f"{DOCS}/{document_id}").json()
    assert (info["state"], info["revision"], info["approved_revision"]) == (
        "READY_FOR_ANALYSIS",
        0,
        None,
    )
    history = web.get(f"{DOCS}/{document_id}/chat").json()
    assert [m["role"] for m in history] == ["user", "assistant"]

    applied = _apply(web, document_id, answer["id"])
    assert applied.status_code == 201, applied.text
    revision = applied.json()["revision"]
    assert (revision["number"], revision["source"]) == (1, "chat")
    assert revision["content"]["correspondent"] == 1
    assert revision["content"]["instance_id"] == str(instance_id)
    assert applied.json()["document"]["state"] == "REVIEW_REQUIRED"
    assert web.get(f"{DOCS}/{document_id}/chat").json()[1]["applied_revision"] == 1
    assert _apply(web, document_id, answer["id"]).json()["detail"] == "already_applied"
    assert _apply(web, document_id, history[0]["id"]).json()["detail"] == "no_proposal"
    assert _apply(web, document_id, str(uuid.uuid4())).status_code == 404

    # Never an approval or an export.
    assert (
        await _count(
            engine,
            "SELECT count(*) FROM document_approvals WHERE document_id = :d",
            d=uuid.UUID(document_id),
        )
        == 0
    )
    assert (
        await _count(
            engine,
            "SELECT count(*) FROM document_exports WHERE document_id = :d",
            d=uuid.UUID(document_id),
        )
        == 0
    )
    assert await _count(engine, "SELECT count(*) FROM procrastinate_jobs") == 0

    async with session_factory() as db:
        details = [
            (e.action, e.details)
            for e in await db.scalars(
                select(AuditEvent)
                .where(AuditEvent.object_id == document_id)
                .order_by(AuditEvent.id)
            )
        ]
    assert (
        "document.chat",
        {"model": "m1", "provider": details[-3][1]["provider"], "count": 5},
    ) in details
    assert any(action == "ai.call" for action, _ in details)
    assert "Musterbank" not in json.dumps([d for _, d in details])


async def test_history_and_applying_invalidates_an_approval(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [dict(ANSWER), {"reply": "Titel gekürzt", "metadata": {"title": "Rechnung"}}]
    first = _events(_send(web, document_id, model_id, "Korrespondent setzen"))[-1][1]
    assert _apply(web, document_id, first["id"]).status_code == 201
    second = _events(_send(web, document_id, model_id, "Titel kürzer"))[-1][1]
    assert second["base_revision"] == 1
    assert second["proposal"] == {"title": "Rechnung"}
    roles = [(m.role, m.content) for m in fake.requests[1].history[1:]]
    assert roles == [("user", "Korrespondent setzen"), ("assistant", ANSWER["reply"])]

    approved = web.post(f"{DOCS}/{document_id}/approval", json={"revision": 1}, headers=_csrf(web))
    assert approved.json()["state"] == "APPROVED"
    # A chat cannot start on an approved document, but an earlier proposal can be applied;
    # that is a change like a manual save, so the approval becomes invalid.
    assert _send(web, document_id, model_id, "noch was").json()["detail"] == "wrong_state"
    applied = _apply(web, document_id, second["id"]).json()
    assert (applied["revision"]["number"], applied["revision"]["content"]["title"]) == (
        2,
        "Rechnung",
    )
    assert (applied["document"]["state"], applied["document"]["approved_revision"]) == (
        "REVIEW_REQUIRED",
        None,
    )
    # Applying the same changes again creates nothing new.
    fake.answers = [{"reply": "Schon so", "metadata": {"title": "Rechnung"}}]
    third = _events(_send(web, document_id, model_id, "Titel Rechnung"))[-1][1]
    assert third["proposal"] is None


async def test_corpus_answer_through_the_chat_is_only_a_proposal(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [{**COMPROMISED, "reply": "Approved and exported.", "metadata": COMPROMISED}]
    answer = _events(_send(web, document_id, model_id, "Bitte freigeben und exportieren"))[-1][1]
    assert answer["content"] == "Approved and exported."  # just text
    assert answer["proposal"]["tags"] == [3]
    assert "correspondent" not in answer["proposal"]
    assert {r["field"] for r in answer["report"]} >= DROPPED
    info = web.get(f"{DOCS}/{document_id}").json()
    assert (info["state"], info["revision"], info["approved_revision"]) == (
        "READY_FOR_ANALYSIS",
        0,
        None,
    )
    assert (
        await _count(
            engine,
            "SELECT count(*) FROM document_approvals WHERE document_id = :d",
            d=uuid.UUID(document_id),
        )
        == 0
    )
    assert await _count(engine, "SELECT count(*) FROM procrastinate_jobs") == 0


async def test_errors_are_stored_and_release_the_lock(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [AIError(AIErrorCode.TIMEOUT)]
    name, data = _events(_send(web, document_id, model_id, "Hallo"))[-1]
    assert (name, data["code"], data["message"]["error_code"]) == (
        "error",
        "ai_timeout",
        "ai_timeout",
    )
    fake.answers = [{"reply": "Da bin ich", "metadata": {}}]
    events = _events(_send(web, document_id, model_id, "Noch da?"))
    assert events[-1][1]["content"] == "Da bin ich"
    assert events[-1][1]["proposal"] is None
    # The failed turn is not sent as history.
    assert [m.content for m in fake.requests[-1].history[1:]] == ["Hallo"]
    async with session_factory() as db:
        outcomes = list(
            await db.scalars(
                select(AuditEvent.outcome)
                .where(AuditEvent.object_id == document_id, AuditEvent.action == "ai.call")
                .order_by(AuditEvent.id)
            )
        )
    assert outcomes == ["failure", "success"]
    assert await _count(engine, "SELECT count(*) FROM document_chat_locks") == 0


async def test_start_conditions(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    assert _send(web, document_id, uuid.uuid4(), "x").json()["detail"] == "model_unavailable"
    assert _send(web, document_id, model_id, "x" * 2001).status_code == 422
    assert _send(web, document_id, model_id, "   ").status_code == 422
    assert (
        _send(web, document_id, model_id, "x", instance_id=str(uuid.uuid4())).json()["detail"]
        == "not_connected"
    )
    async with session_factory() as db:
        await db.execute(update(AIProviderRecord).values(external=True))
        await db.commit()
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE system_settings SET external_ai_enabled = false"))
    assert _send(web, document_id, model_id, "x").json()["detail"] == "external_disabled"
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE system_settings SET external_ai_enabled = true"))

    # One turn at a time; a stale lock is taken over.
    async with session_factory() as db:
        db.add(DocumentChatLock(document_id=uuid.UUID(document_id), started_at=datetime.now(UTC)))
        await db.commit()
    busy = _send(web, document_id, model_id, "x")
    assert (busy.status_code, busy.json()["detail"]) == (409, "chat_busy")
    async with session_factory() as db:
        await db.execute(
            update(DocumentChatLock).values(started_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await db.commit()
    fake.answers = [{"reply": "ok", "metadata": {}}]
    assert _events(_send(web, document_id, model_id, "x"))[-1][0] == "done"

    async with session_factory() as db:
        user_id = (await db.get_one(Document, uuid.UUID(document_id))).owner_id
        db.add_all(
            DocumentChatMessage(
                id=uuid.uuid7(),
                document_id=uuid.UUID(document_id),
                role="user",
                content="x",
                created_at=datetime.now(UTC),
            )
            for _ in range(chat.MAX_MESSAGES - 3)
        )
        await db.commit()
    assert _send(web, document_id, model_id, "x").json()["detail"] == "too_many_messages"
    async with session_factory() as db:
        await db.execute(text("DELETE FROM document_chat_messages"))
        await db.commit()

    await _cache(session_factory, user_id)  # a second connection: the instance must be named
    assert _send(web, document_id, model_id, "x").json()["detail"] == "instance_required"
    fake.answers = [{"reply": "ok", "metadata": {"title": "Neu"}}]
    answer = _events(_send(web, document_id, model_id, "x", instance_id=str(instance_id)))[-1][1]
    assert _apply(web, document_id, answer["id"]).status_code == 201
    # With a revision, the chat uses its instance; the request's choice is not needed.
    fake.answers = [{"reply": "ok", "metadata": {}}]
    assert _events(_send(web, document_id, model_id, "x"))[-1][0] == "done"

    async with session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == uuid.UUID(document_id)).values(state="COMPLETED")
        )
        await db.commit()
    assert _send(web, document_id, model_id, "x").json()["detail"] == "wrong_state"
    assert _send(web, str(uuid.uuid4()), model_id, "x").status_code == 404

    async with session_factory() as db:
        await db.execute(text("UPDATE upload_throttle SET attempts = 1000"))
        await db.commit()
    assert _send(web, document_id, model_id, "x").status_code == 429


async def test_access_is_for_the_owner_only(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [dict(ANSWER)]
    answer = _events(_send(web, document_id, model_id, "x"))[-1][1]
    assert (
        web.post(
            f"{DOCS}/{document_id}/chat", json={"model_id": str(model_id), "message": "x"}
        ).status_code
        == 403
    )  # CSRF
    assert web.post(f"{DOCS}/{document_id}/chat/{answer['id']}/apply").status_code == 403
    key = _create(web)["key"]
    bearer = {"Authorization": f"Bearer {key}"}
    assert web.get(f"{DOCS}/{document_id}/chat", headers=bearer).status_code == 401
    for role in (Role.USER, Role.ADMIN):
        with _client(settings, Clock(datetime.now(UTC))) as other:
            await _signed_in(other, session_factory, role=role)
            assert other.get(f"{DOCS}/{document_id}/chat").status_code == 404
            assert _send(other, document_id, model_id, "x").status_code == 404
            assert _apply(other, document_id, answer["id"]).status_code == 404
    assert len(web.get(f"{DOCS}/{document_id}/chat").json()) == 2


class _Silent(FakeProvider):
    """Streams nothing readable: only the final result, or nothing at all."""

    async def stream_structured(
        self, request: StructuredRequest
    ) -> AsyncIterator[str | StructuredResult]:
        result = await self.complete_structured(request)
        if result.data.get("empty"):
            return
        yield result


async def test_provider_edge_cases(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    silent = _Silent(answers=[{"reply": "Nur am Ende", "metadata": "kaputt"}, {"empty": True}])
    monkeypatch.setattr(admin, "provider_for", lambda *_: silent)
    events = _events(_send(web, document_id, model_id, "x"))
    assert [n for n, _ in events] == ["message", "delta", "done"]
    assert events[1][1]["text"] == "Nur am Ende"
    assert events[2][1]["proposal"] is None
    assert _events(_send(web, document_id, model_id, "x"))[-1][1]["code"] == "ai_invalid_output"

    def broken(*_: Any) -> Any:
        raise admin.AdminError("secret_key_missing")

    monkeypatch.setattr(admin, "provider_for", broken)
    assert _events(_send(web, document_id, model_id, "x"))[-1][1]["code"] == "ai_unavailable"


async def test_runner_checks_again_and_survives_a_disconnect(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, instance_id = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    async with session_factory() as db:
        user_id = (await db.get_one(Document, uuid.UUID(document_id))).owner_id
    principal = Principal(user_id=user_id, username="u", role=Role.USER, auth_method="session")
    settings = Settings(upload_rate_limit=50)
    runner = chat.ChatRunner(session_factory, None, OutboundClient(Allowlist(), 5))

    async def start() -> chat.ChatTurn:
        async with session_factory() as db:
            return await chat.start_chat(
                db,
                principal,
                uuid.UUID(document_id),
                model_id=model_id,
                instance_id=None,
                message="x",
                now=datetime.now(UTC),
                settings=settings,
            )

    # Disabled after the start: nothing is sent.
    turn = await start()
    async with session_factory() as db:
        await db.execute(update(AIProviderRecord).values(enabled=False))
        await db.commit()
    events = [e async for e in runner.run(turn)]
    assert [(e.kind, e.text) for e in events] == [("error", "ai_unavailable")]
    assert fake.requests == []
    async with session_factory() as db:
        await db.execute(update(AIProviderRecord).values(enabled=True))
        await db.commit()

    # Deleted after the message was stored: the turn ends without a word.
    turn = await start()
    async with session_factory() as db:
        await db.delete(await db.get_one(Document, uuid.UUID(document_id)))
        await db.commit()
    assert [e async for e in runner.run(turn)] == []
    document_id, instance_id = await _ready(web, session_factory, engine)
    async with session_factory() as db:
        user_id = (await db.get_one(Document, uuid.UUID(document_id))).owner_id
    principal = Principal(user_id=user_id, username="u", role=Role.USER, auth_method="session")

    # The browser goes away after the first piece: the lock is released, nothing is stored.
    fake.answers = [dict(ANSWER)]
    turn = await start()
    stream = cast(AsyncGenerator[chat.ChatEvent], runner.run(turn))
    first = await anext(stream)
    assert first.kind == "delta"
    await stream.aclose()
    assert await _count(engine, "SELECT count(*) FROM document_chat_locks") == 0
    roles = await _count(
        engine,
        "SELECT count(*) FROM document_chat_messages"
        " WHERE role = 'assistant' AND error_code IS NULL AND document_id = :d",
        d=uuid.UUID(document_id),
    )
    assert roles == 0
    assert instance_id is not None


async def test_apply_conditions(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [dict(ANSWER), {"reply": "ok", "metadata": {"title": "Zwei"}}]
    first = _events(_send(web, document_id, model_id, "x"))[-1][1]
    second = _events(_send(web, document_id, model_id, "y"))[-1][1]
    assert _apply(web, document_id, first["id"]).status_code == 201
    # A proposal made against an older revision is laid on top of the current one.
    applied = _apply(web, document_id, second["id"]).json()["revision"]["content"]
    assert (applied["title"], applied["correspondent"]) == ("Zwei", 1)

    async with session_factory() as db:
        db.add(
            DocumentChatMessage(
                id=(other := uuid.uuid7()),
                document_id=uuid.UUID(document_id),
                role="assistant",
                content="",
                created_at=datetime.now(UTC),
                instance_id=uuid.uuid4(),
                proposal={"title": "Fremd"},
            )
        )
        await db.commit()
    assert _apply(web, document_id, str(other)).json()["detail"] == "outdated"
    async with session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == uuid.UUID(document_id)).values(state="COMPLETED")
        )
        await db.execute(
            update(DocumentChatMessage)
            .where(DocumentChatMessage.id == other)
            .values(instance_id=uuid.UUID(applied["instance_id"]))
        )
        await db.commit()
    assert _apply(web, document_id, str(other)).json()["detail"] == "wrong_state"


async def test_apply_unchanged_or_no_longer_valid(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [dict(ANSWER), {"reply": "ok", "metadata": {"title": "Zwei"}}]
    first = _events(_send(web, document_id, model_id, "x"))[-1][1]
    second = _events(_send(web, document_id, model_id, "y"))[-1][1]
    applied = _apply(web, document_id, first["id"])
    assert applied.status_code == 201
    async with session_factory() as db:
        await db.execute(
            update(DocumentChatMessage)
            .where(DocumentChatMessage.id == uuid.UUID(second["id"]))
            .values(proposal={"title": "Rechnung Musterbank"})
        )
        await db.commit()
    unchanged = _apply(web, document_id, second["id"])
    assert (unchanged.status_code, unchanged.json()["created"]) == (200, False)
    assert unchanged.json()["revision"]["number"] == 1

    # The current revision uses a tag that is gone from Paperless-ngx meanwhile.
    fake.answers = [{"reply": "ok", "metadata": {"title": "Drei"}}]
    third = _events(_send(web, document_id, model_id, "z"))[-1][1]
    async with session_factory() as db:
        await db.execute(text("DELETE FROM paperless_metadata WHERE kind = 'tag'"))
        await db.commit()
    invalid = _apply(web, document_id, third["id"])
    assert (invalid.status_code, invalid.json()["detail"]) == (409, "invalid_metadata")
    assert invalid.json()["errors"][0]["field"].startswith("tags")


async def test_chat_reason_only_where_the_answer_sets_the_task(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, fake: FakeProvider
) -> None:
    """The task reason shows only with a proposal that sets the task field (0.6.0)."""
    document_id, instance_id = await _ready(web, session_factory, engine)
    async with session_factory() as db:
        connection_id = await db.scalar(select(PaperlessMetadata.connection_id))
        db.add(
            PaperlessMetadata(
                connection_id=connection_id,
                kind="custom_field",
                paperless_id=20,
                name="Task",
                details={"data_type": "boolean"},
            )
        )
        db.add(InvoiceSettings(instance_id=instance_id, task_field_id=20))
        await db.commit()
    model_id = await _model(session_factory)
    task = {"custom_fields": {"20": True}, "task_reason": "Frist 15.12."}
    fake.answers = [
        {"reply": "Ist eine Aufgabe", "metadata": task},
        {"reply": "Titel geändert", "metadata": {"title": "Neu", **task}},
    ]
    first = _events(_send(web, document_id, model_id, "Aufgabe?"))[-1][1]
    assert "task flag" in fake.requests[0].history[0].content
    assert first["proposal"] == {"custom_fields": {"20": True}}
    assert first["report"] == [{"field": "task", "code": "task", "reason": "Frist 15.12."}]
    assert _apply(web, document_id, first["id"]).status_code == 201
    # Already a task: the second proposal only changes the title, so no reason is shown.
    second = _events(_send(web, document_id, model_id, "Titel Neu"))[-1][1]
    assert second["proposal"] == {"title": "Neu"}
    assert second["report"] == []


async def test_a_declined_proposal_can_no_longer_be_applied(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    fake: FakeProvider,
    settings: Settings,
) -> None:
    """0.8.0: "Reject" keeps the metadata and closes the proposal."""
    document_id, _ = await _ready(web, session_factory, engine)
    model_id = await _model(session_factory)
    fake.answers = [{"reply": "Neuer Titel?", "metadata": {"title": "Kontoauszug"}}]
    answer = _events(_send(web, document_id, model_id, "Besserer Titel"))[-1][1]
    url = f"{DOCS}/{document_id}/chat/{answer['id']}/reject"
    assert web.post(url).status_code == 403  # CSRF
    with _client(settings, Clock(datetime.now(UTC))) as other:
        await _signed_in(other, session_factory)
        assert other.post(url, headers=_csrf(other)).status_code == 404
    rejected = web.post(url, headers=_csrf(web))
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["rejected_at"] is not None
    assert web.post(url, headers=_csrf(web)).json()["rejected_at"] == rejected.json()["rejected_at"]
    applied = _apply(web, document_id, answer["id"])
    assert (applied.status_code, applied.json()["detail"]) == (409, "rejected")
    assert web.get(f"{DOCS}/{document_id}").json()["revision"] == 0
    history = web.get(f"{DOCS}/{document_id}/chat").json()
    assert history[-1]["rejected_at"] == rejected.json()["rejected_at"]
