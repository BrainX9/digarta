"""Creating a correspondent the AI proposed, after the user's confirmation (0.6.0, ADR-0016)."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.api.v1.paperless import get_secret_box
from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.core.crypto import generate_key
from digarta.documents import revisions
from digarta.documents.correspondents import _find
from digarta.ingestion.models import Document
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_invoices import Paperless, _client, _outbound, _setup
from tests.integration.test_upload_api import UPLOAD, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


class CorrespondentPaperless(Paperless):
    """GET (by name) and POST of /api/correspondents/ like Paperless-ngx 3.5.1."""

    def __init__(self) -> None:
        super().__init__()
        self.correspondents: list[dict[str, Any]] = [{"id": 1, "name": "Musterbank AG"}]
        self.post_status = 201
        self.timeout_once = False

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path != "/api/correspondents/":
            return super().__call__(request)
        self.requests.append(request)
        if request.method == "GET":
            name = request.url.params["name__iexact"].casefold()
            found = [c for c in self.correspondents if c["name"].casefold() == name]
            return httpx2.Response(200, content=json.dumps({"count": 1, "results": found}))
        if self.post_status != 201:
            return httpx2.Response(self.post_status)
        body = json.loads(request.content)
        created = {"id": 40 + len(self.correspondents), "name": body["name"]}
        self.correspondents.append(created)
        if self.timeout_once:
            self.timeout_once = False
            raise httpx2.ReadTimeout("slow", request=request)
        return httpx2.Response(201, content=json.dumps(created))

    def posts(self) -> list[dict[str, Any]]:
        return [
            json.loads(r.content)
            for r in self.requests
            if r.method == "POST" and r.url.path == "/api/correspondents/"
        ]


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        for statement in (
            "DELETE FROM paperless_instances",
            "DELETE FROM paperless_check_throttle",
            "DELETE FROM procrastinate_jobs",
            "DELETE FROM upload_throttle",
        ):
            await connection.execute(text(statement))


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    key = tmp_path / "digarta.key"
    key.write_text(generate_key())
    return Settings(
        database_url=database_url,
        secret_key_file=key,
        outbound_allowed_private=("paperless",),
        upload_rate_limit=50,
    )


@pytest.fixture
def paperless() -> CorrespondentPaperless:
    return CorrespondentPaperless()


@pytest.fixture
def web(settings: Settings, paperless: CorrespondentPaperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _document(
    web: TestClient, settings: Settings, paperless: Paperless, factory: Factory
) -> str:
    """A document of the signed-in user with revision 1 on the connected instance."""
    instance_id = await _setup(web, settings, paperless, factory)
    document_id: str = web.post(
        UPLOAD,
        files={"file": ("brief.pdf", synthetic_pdf(), "application/pdf")},
        headers=_csrf(web),
    ).json()["id"]
    async with factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="READY_FOR_ANALYSIS")
        )
        await db.execute(
            update(PaperlessConnection).values(metadata_refreshed_at=datetime.now(UTC))
        )
        await db.commit()
    saved = web.post(
        f"{DOCS}/{document_id}/revisions",
        json={"base_revision": 0, "content": {"instance_id": instance_id, "title": "Brief"}},
        headers=_csrf(web),
    )
    assert saved.status_code == 201, saved.text
    return document_id


def _create_correspondent(web: TestClient, document_id: str, name: str, base: int = 1) -> Any:
    return web.post(
        f"{DOCS}/{document_id}/correspondents",
        json={"name": name, "base_revision": base},
        headers=_csrf(web),
    )


async def test_create_and_apply(
    web: TestClient,
    settings: Settings,
    paperless: CorrespondentPaperless,
    session_factory: Factory,
) -> None:
    document_id = await _document(web, settings, paperless, session_factory)
    done = _create_correspondent(web, document_id, "  Stadtwerke Musterstadt  ")
    assert done.status_code == 201, done.text
    body = done.json()
    assert (body["correspondent"], body["correspondent_name"], body["correspondent_created"]) == (
        41,
        "Stadtwerke Musterstadt",
        True,
    )
    assert (body["revision"]["number"], body["revision"]["content"]["correspondent"]) == (2, 41)
    assert body["revision"]["content"]["title"] == "Brief"  # nothing else changed
    assert body["document"]["approved_revision"] is None  # the export needs its own approval
    # Paperless-ngx must not auto-assign it to other documents.
    assert paperless.posts() == [{"name": "Stadtwerke Musterstadt", "matching_algorithm": 0}]
    async with session_factory() as db:
        cached = await db.scalar(
            select(PaperlessMetadata.name).where(PaperlessMetadata.paperless_id == 41)
        )
        events = list(
            await db.scalars(select(AuditEvent).where(AuditEvent.action == "correspondent.create"))
        )
    assert cached == "Stadtwerke Musterstadt"  # usable at once
    assert len(events) == 1
    assert str(events[0].object_id).endswith(":41")

    # The same name again (any case) uses the existing one: nothing is created twice.
    again = _create_correspondent(web, document_id, "stadtwerke musterstadt", base=2)
    assert again.status_code == 201
    assert (again.json()["correspondent"], again.json()["correspondent_created"]) == (41, False)
    assert again.json()["created"] is False  # same content: no new revision
    assert len(paperless.posts()) == 1


async def test_existing_name_in_paperless_is_used(
    web: TestClient,
    settings: Settings,
    paperless: CorrespondentPaperless,
    session_factory: Factory,
) -> None:
    document_id = await _document(web, settings, paperless, session_factory)
    paperless.correspondents.append({"id": 77, "name": "Hausverwaltung Beispiel"})
    done = _create_correspondent(web, document_id, "HAUSVERWALTUNG  Beispiel")
    assert (done.json()["correspondent"], done.json()["correspondent_created"]) == (77, False)
    assert paperless.posts() == []


async def test_timeout_is_checked_by_name(
    web: TestClient,
    settings: Settings,
    paperless: CorrespondentPaperless,
    session_factory: Factory,
) -> None:
    document_id = await _document(web, settings, paperless, session_factory)
    paperless.timeout_once = True  # created, but the answer never arrived
    done = _create_correspondent(web, document_id, "Langsam GmbH")
    assert done.status_code == 201, done.text
    assert (done.json()["correspondent"], done.json()["revision"]["number"]) == (41, 2)
    assert len(paperless.posts()) == 1


async def test_refusals_change_nothing(
    web: TestClient,
    settings: Settings,
    paperless: CorrespondentPaperless,
    session_factory: Factory,
) -> None:
    document_id = await _document(web, settings, paperless, session_factory)
    assert _create_correspondent(web, document_id, "Neu", base=5).json()["detail"] == (
        "revision_outdated"
    )
    assert paperless.posts() == []
    assert (
        web.post(
            f"{DOCS}/{document_id}/correspondents", json={"name": "X", "base_revision": 1}
        ).status_code
        == 403
    )  # CSRF
    assert _create_correspondent(web, document_id, "   ").status_code == 422
    assert _create_correspondent(web, str(uuid.uuid4()), "Neu").status_code == 404

    paperless.post_status = 403  # the user's Paperless-ngx account may not create it
    refused = _create_correspondent(web, document_id, "Neu")
    assert (refused.status_code, refused.json()["detail"]) == (409, "permission_denied")
    assert web.get(f"{DOCS}/{document_id}/revisions").json()[0]["number"] == 1

    # API keys cannot create correspondents; only a signed-in session can.
    key = _create(web)["key"]
    with_key = web.post(
        f"{DOCS}/{document_id}/correspondents",
        json={"name": "Neu", "base_revision": 1},
        headers={"Authorization": f"Bearer {key}"},
    )
    assert with_key.status_code == 401  # the revision endpoints take no API keys at all

    # Another user never reaches the document.
    with _client(settings, paperless) as other:
        await _signed_in(other, session_factory)
        assert _create_correspondent(other, document_id, "Neu").status_code == 404


async def test_created_but_not_applied(
    web: TestClient,
    settings: Settings,
    paperless: CorrespondentPaperless,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = await _document(web, settings, paperless, session_factory)

    async def outdated(*_: object, **__: object) -> None:
        raise revisions.RevisionError("revision_outdated")

    monkeypatch.setattr(revisions, "save_revision", outdated)
    partial = _create_correspondent(web, document_id, "Teilweise KG")
    assert partial.status_code == 409
    assert partial.json() == {"detail": "created_not_applied", "correspondent": 41}
    async with session_factory() as db:  # created, cached and audited all the same
        assert await db.scalar(
            select(PaperlessMetadata.name).where(PaperlessMetadata.paperless_id == 41)
        )
        assert await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "correspondent.create")
        )


async def test_rare_conditions_create_nothing(
    web: TestClient,
    settings: Settings,
    paperless: CorrespondentPaperless,
    session_factory: Factory,
) -> None:
    """Every refusal before Paperless-ngx is asked leaves Paperless-ngx untouched."""
    document_id = await _document(web, settings, paperless, session_factory)
    doc_uuid = uuid.UUID(document_id)

    def detail(name: str = "Neu") -> str:
        return str(_create_correspondent(web, document_id, name).json()["detail"])

    async with session_factory() as db:  # the transfer is running: no changes
        await db.execute(update(Document).where(Document.id == doc_uuid).values(state="EXPORTING"))
        await db.commit()
    assert detail() == "wrong_state"
    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == doc_uuid)
            .values(state="REVIEW_REQUIRED", revision_count=0)
        )
        await db.commit()
    assert (
        web.post(
            f"{DOCS}/{document_id}/correspondents",
            json={"name": "Neu", "base_revision": 0},
            headers=_csrf(web),
        ).status_code
        == 422
    )  # base_revision >= 1
    async with session_factory() as db:  # a revision number without its revision
        await db.execute(update(Document).where(Document.id == doc_uuid).values(revision_count=2))
        await db.commit()
    assert _create_correspondent(web, document_id, "Neu", base=2).json()["detail"] == "no_revision"
    async with session_factory() as db:
        await db.execute(update(Document).where(Document.id == doc_uuid).values(revision_count=1))
        await db.execute(update(PaperlessConnection).values(token_ciphertext=b"x" * 40))
        await db.commit()
    assert detail() == "token_unreadable"
    web.app.dependency_overrides[get_secret_box] = lambda: None  # type: ignore[attr-defined]
    assert detail() == "encryption_unavailable"
    async with session_factory() as db:
        await db.execute(text("DELETE FROM paperless_connections"))
        await db.commit()
    assert detail() == "not_connected"
    assert paperless.posts() == []
    assert [r for r in paperless.requests if r.url.path == "/api/correspondents/"] == []


async def test_invalid_answer_from_paperless(
    web: TestClient,
    settings: Settings,
    paperless: CorrespondentPaperless,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = await _document(web, settings, paperless, session_factory)
    original = paperless.__call__

    def broken(request: httpx2.Request) -> httpx2.Response:
        answer = original(request)
        if request.method == "POST" and request.url.path == "/api/correspondents/":
            return httpx2.Response(201, content=b'{"id": "x"}')
        return answer

    monkeypatch.setattr(CorrespondentPaperless, "__call__", lambda _, r: broken(r))
    result = _create_correspondent(web, document_id, "Kaputt")
    assert (result.status_code, result.json()["detail"]) == (409, "invalid_response")
    assert web.get(f"{DOCS}/{document_id}/revisions").json()[0]["number"] == 1
    # A lookup answer that is no list is read as "not found".
    assert await _find_tolerates_garbage(settings)


async def _find_tolerates_garbage(settings: Settings) -> bool:
    garbage = cast(Paperless, lambda _: httpx2.Response(200, content=b'{"results": 3}'))
    found = await _find(_outbound(settings, garbage), "http://paperless:8000", "t", "x")
    return found is None
