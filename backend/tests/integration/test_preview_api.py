"""Document preview and text endpoints: owner only, safe headers, right file (#23)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.core.config import Settings, get_settings
from digarta.jobs.worker import run_workers
from digarta.users.models import Role
from tests.emails import as_bytes, message
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import UPLOAD, _client
from tests.pdfs import javascript_pdf, text_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:  # workers use the wall clock
        yield client


def _upload(web: TestClient, data: bytes, name: str, mime: str = "application/pdf") -> str:
    response = web.post(UPLOAD, files={"file": (name, data, mime)}, headers=_csrf(web))
    assert response.status_code == 201, response.text
    document_id: str = response.json()["id"]
    return document_id


async def _drain() -> None:
    await run_workers(get_settings(), wait=False)


def _assert_safe(response: object) -> None:
    headers = response.headers  # type: ignore[attr-defined]
    assert headers["content-type"] == "application/pdf"
    assert headers["content-disposition"].startswith("attachment")
    assert headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert headers["cache-control"] == "private, no-store"
    assert headers["x-content-type-options"] == "nosniff"


async def test_pdf_preview_is_the_original_without_ocr(
    web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    data = javascript_pdf()
    document_id = _upload(web, data, "js.pdf")
    response = web.get(f"{DOCS}/{document_id}/preview")  # available even before processing
    assert response.status_code == 200
    assert response.content == data
    _assert_safe(response)


async def test_ocr_version_is_preferred(
    web: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web, text_pdf("Synthetic original with enough text."), "a.pdf")
    derived = data_dir / "derived" / uuid.UUID(document_id).hex[-2:] / document_id
    derived.mkdir(parents=True)
    (derived / "ocr.pdf").write_bytes(b"%PDF-1.7 synthetic ocr version")
    assert web.get(f"{DOCS}/{document_id}/preview").content == b"%PDF-1.7 synthetic ocr version"


async def test_email_preview_is_the_body_pdf_never_the_eml(
    web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web, as_bytes(message()), "mail.eml", "message/rfc822")
    assert web.get(f"{DOCS}/{document_id}/preview").status_code == 409  # not processed yet
    await _drain()
    response = web.get(f"{DOCS}/{document_id}/preview")
    assert response.status_code == 200
    assert response.content.startswith(b"%PDF")
    assert b"From: Alice" not in response.content[:200]  # a generated PDF, not the raw message
    _assert_safe(response)


async def test_texts_per_page(web: TestClient, session_factory: Factory) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(
        web, text_pdf("First synthetic page text here.", "Second synthetic page text."), "t.pdf"
    )
    assert web.get(f"{DOCS}/{document_id}/texts").json() == []
    await _drain()
    texts = web.get(f"{DOCS}/{document_id}/texts").json()
    assert [(t["page"], t["source"]) for t in texts] == [(1, "native"), (2, "native")]
    assert "Second synthetic page" in texts[1]["text"]


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_other_users_get_404(
    settings: Settings, web: TestClient, session_factory: Factory, role: Role
) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web, text_pdf("Private synthetic document text."), "p.pdf")
    with _client(settings, Clock(datetime.now(UTC))) as other:
        await _signed_in(other, session_factory, role=role)
        for suffix in ("preview", "texts"):
            foreign = other.get(f"{DOCS}/{document_id}/{suffix}")
            unknown = other.get(f"{DOCS}/{uuid.uuid4()}/{suffix}")
            assert foreign.status_code == unknown.status_code == 404
            assert foreign.json() == unknown.json()


async def test_api_keys_and_anonymous_requests_are_refused(
    settings: Settings, web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web, text_pdf("Synthetic document for key test."), "k.pdf")
    headers = {"Authorization": f"Bearer {_create(web)['key']}"}
    with _client(settings, Clock(datetime.now(UTC))) as bare:
        for suffix in ("preview", "texts"):
            assert bare.get(f"{DOCS}/{document_id}/{suffix}", headers=headers).status_code == 401
            assert bare.get(f"{DOCS}/{document_id}/{suffix}").status_code == 401
