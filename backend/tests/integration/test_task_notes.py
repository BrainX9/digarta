"""Paperless-ngx notes in the task detail view (0.6.5, ADR-0017): list, create as Markdown,
delete only own notes, against a fake Paperless-ngx."""

import json
import re
import uuid
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.invoices.notes import MAX_NOTE_LENGTH, clean_note
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_document_save import _clean, _exported, _prepared, settings
from tests.integration.test_invoices import _client
from tests.integration.test_task_detail import Paperless as DetailPaperless

pytestmark = pytest.mark.integration

__all__ = ["_clean", "settings"]  # fixtures shared with test_document_save

Factory = async_sessionmaker[AsyncSession]
NOTES = re.compile(r"^/api/documents/(\d+)/notes/$")
ALICE = {"id": 2, "username": "alice", "first_name": "", "last_name": ""}
BOB = {"id": 3, "username": "bob", "first_name": "", "last_name": ""}


class Paperless(DetailPaperless):
    """Notes like Paperless-ngx 3.5.1: GET, POST and DELETE ?id= answer with all notes."""

    def __init__(self) -> None:
        super().__init__()
        self.notes: dict[int, list[Any]] = {
            1: [
                {
                    "id": 10,
                    "note": "Alt\r\nzweite Zeile\x07",
                    "created": "2026-11-30T08:00:00Z",
                    "user": BOB,
                },
                {
                    "id": 11,
                    "note": "**Bitte** bis Freitag",
                    "format": "markdown",
                    "created": "2026-12-01T08:00:00Z",
                    "user": ALICE,
                },
            ]
        }
        self.notes_status = 200
        self.ui_settings_status = 200

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/ui_settings/" and self.ui_settings_status != 200:
            return httpx2.Response(self.ui_settings_status)
        match = NOTES.match(request.url.path)
        if match is None:
            return super().__call__(request)
        self.requests.append(request)
        if self.notes_status != 200:
            return httpx2.Response(self.notes_status)
        notes = self.notes.setdefault(int(match[1]), [])
        if request.method == "POST":
            body = json.loads(request.content)
            notes.append(
                {
                    "id": 100 + len(notes),
                    "note": body["note"],
                    "format": body.get("format", "plain"),
                    "created": "2026-12-07T12:00:00Z",
                    "user": ALICE,
                }
            )
        if request.method == "DELETE":
            note_id = int(request.url.params["id"])
            notes[:] = [n for n in notes if n["id"] != note_id]
        return httpx2.Response(200, content=json.dumps(notes))


@pytest.fixture
def paperless() -> Paperless:
    return Paperless()


@pytest.fixture
def web(settings: Settings, paperless: Paperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


def _url(instance_id: uuid.UUID, paperless_id: int = 1) -> str:
    return f"/api/v1/tasks/{instance_id}/{paperless_id}/notes"


def _sent(paperless: Paperless, method: str) -> list[httpx2.Request]:
    return [r for r in paperless.requests if r.method == method and "/notes/" in r.url.path]


async def _ready(
    web: TestClient, settings: Settings, paperless: Paperless, factory: Factory
) -> uuid.UUID:
    instance_id, _ = await _prepared(web, settings, paperless, factory)
    return instance_id


async def _actions(factory: Factory, instance_id: uuid.UUID) -> list[AuditEvent]:
    async with factory() as db:
        return list(
            await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.action.startswith("paperless_note."),
                    AuditEvent.object_id.startswith(f"{instance_id}:"),
                )
            )
        )


def test_clean_note() -> None:
    assert clean_note("  a\r\nb\rc\x00\x1b[31m‮\tx ‍ ") == "a\nb\nc[31m\tx ‍"
    assert clean_note("x" * (MAX_NOTE_LENGTH + 5)) == "x" * MAX_NOTE_LENGTH


async def test_lists_all_notes_newest_first(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    response = web.get(_url(instance_id))
    assert response.status_code == 200, response.text
    notes = response.json()["notes"]
    assert [(n["id"], n["author"], n["own"], n["markdown"]) for n in notes] == [
        (11, "alice", True, True),
        (10, "bob", False, False),
    ]
    assert notes[1]["text"] == "Alt\nzweite Zeile"  # control characters removed
    assert notes[0]["created"].startswith("2026-12-01T08:00:00")


async def test_creates_a_markdown_note(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    text = "## Erledigen\r\n- [ ] Anrufen\n- [x] Zahlen\x00"
    response = web.post(_url(instance_id), json={"text": text}, headers=_csrf(web))
    assert response.status_code == 201, response.text
    [post] = _sent(paperless, "POST")
    assert json.loads(post.content) == {
        "note": "## Erledigen\n- [ ] Anrufen\n- [x] Zahlen",
        "format": "markdown",
    }
    first = response.json()["notes"][0]
    assert (first["own"], first["markdown"]) == (True, True)
    [event] = await _actions(session_factory, instance_id)
    assert event.action == "paperless_note.create"
    assert event.object_id == f"{instance_id}:1"
    assert "Anrufen" not in json.dumps(event.details)  # no note text in the audit log


async def test_refuses_empty_long_and_unexpected_notes(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    empty = web.post(_url(instance_id), json={"text": " \x00\n "}, headers=_csrf(web))
    assert (empty.status_code, empty.json()["detail"]) == (409, "empty_note")
    long = web.post(
        _url(instance_id), json={"text": "x" * (MAX_NOTE_LENGTH + 1)}, headers=_csrf(web)
    )
    assert long.status_code == 422
    extra = web.post(_url(instance_id), json={"text": "x", "format": "html"}, headers=_csrf(web))
    assert extra.status_code == 422
    assert web.post(_url(instance_id), json={"text": "x"}).status_code == 403  # no CSRF token
    paperless.notes_status = 403
    denied = web.post(_url(instance_id), json={"text": "x"}, headers=_csrf(web))
    assert (denied.status_code, denied.json()["detail"]) == (409, "permission_denied")
    assert len(_sent(paperless, "POST")) == 1  # only the last one reached Paperless-ngx
    assert await _actions(session_factory, instance_id) == []


async def test_deletes_only_own_notes(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    foreign = web.delete(f"{_url(instance_id)}/10", headers=_csrf(web))
    assert (foreign.status_code, foreign.json()["detail"]) == (403, "not_own")
    missing = web.delete(f"{_url(instance_id)}/999", headers=_csrf(web))
    assert missing.status_code == 404
    assert _sent(paperless, "DELETE") == []

    paperless.ui_settings_status = 403
    unknown = web.delete(f"{_url(instance_id)}/11", headers=_csrf(web))
    assert (unknown.status_code, unknown.json()["detail"]) == (403, "owner_unknown")
    assert _sent(paperless, "DELETE") == []

    paperless.ui_settings_status = 200
    own = web.delete(f"{_url(instance_id)}/11", headers=_csrf(web))
    assert own.status_code == 200, own.text
    assert [n["id"] for n in own.json()["notes"]] == [10]
    [request] = _sent(paperless, "DELETE")
    assert dict(request.url.params) == {"id": "11"}
    assert request.content == b""
    [event] = await _actions(session_factory, instance_id)
    assert (event.action, event.details) == ("paperless_note.delete", {"target": "11"})


async def test_notes_only_of_own_documents(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    assert web.get(_url(instance_id, 999)).status_code == 404
    assert web.get(_url(uuid.uuid4())).status_code == 404
    with _client(settings, paperless) as other:
        await _signed_in(other, session_factory)
        assert other.get(_url(instance_id)).status_code == 404
        assert (
            other.post(_url(instance_id), json={"text": "x"}, headers=_csrf(other)).status_code
            == 404
        )
        assert other.delete(f"{_url(instance_id)}/11", headers=_csrf(other)).status_code == 404
    assert _sent(paperless, "POST") == []
    assert _sent(paperless, "DELETE") == []

    # A document the user transferred with DIGARTA (not in the cache) has notes too.
    paperless.documents.append({**paperless.documents[1], "id": 77})
    await _exported(web, settings, paperless, session_factory, instance_id, 77)
    created = web.post(_url(instance_id, 77), json={"text": "Neu"}, headers=_csrf(web))
    assert created.status_code == 201, created.text
    assert [n["text"] for n in created.json()["notes"]] == ["Neu"]


async def test_unusable_answers(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    paperless.notes[1] = [  # deliberately broken answers
        {"id": "x", "note": "kaputt"},
        {"id": 5, "note": None},
        "kein Objekt",
        {"id": 6, "note": "ok", "user": None, "created": "gestern"},
    ]
    notes = web.get(_url(instance_id)).json()["notes"]
    assert notes == [
        {"id": 6, "text": "ok", "markdown": False, "created": None, "author": None, "own": False}
    ]
    paperless.notes_status = 500
    failed = web.get(_url(instance_id))
    assert (failed.status_code, failed.json()["detail"]) == (409, "invalid_response")
