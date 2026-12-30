"""The invoice document next to the invoice (0.10.0): PDF from Paperless-ngx with the user's
own token, only for the user's own cached documents, never stored, off with "link" previews."""

import uuid
from collections.abc import Iterator

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.core.config import Settings
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_document_save import Paperless as SavingPaperless
from tests.integration.test_document_save import _clean, _exported, _prepared, settings
from tests.integration.test_invoices import _client

pytestmark = pytest.mark.integration

__all__ = ["_clean", "settings"]  # fixtures shared with test_document_save

Factory = async_sessionmaker[AsyncSession]
PDF = b"%PDF-1.7\n" + b"0" * 64 + b"\n%%EOF\n"
INVOICES = "/api/v1/invoices"


class Paperless(SavingPaperless):
    """Adds the preview endpoint (archived PDF, else the original)."""

    def __init__(self) -> None:
        super().__init__()
        self.preview = PDF
        self.preview_status = 200

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("/preview/"):
            self.requests.append(request)
            return httpx2.Response(
                self.preview_status, content=self.preview, headers={"Content-Type": "text/html"}
            )
        return super().__call__(request)


@pytest.fixture
def paperless() -> Paperless:
    return Paperless()


@pytest.fixture
def web(settings: Settings, paperless: Paperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


def _url(instance_id: uuid.UUID, paperless_id: int = 1) -> str:
    return f"{INVOICES}/{instance_id}/{paperless_id}/document"


def _previews(paperless: Paperless) -> list[httpx2.Request]:
    return [r for r in paperless.requests if r.url.path.endswith("/preview/")]


async def test_document_of_an_own_invoice(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, _ = await _prepared(web, settings, paperless, session_factory)
    assert web.get(f"{INVOICES}/{instance_id}/1").json()["preview"] == "thumbnail"

    response = web.get(_url(instance_id))
    assert response.status_code == 200, response.text
    assert response.content == PDF
    assert response.headers["content-type"] == "application/pdf"  # never Paperless' type
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"].startswith("attachment")
    assert "sandbox" in response.headers["content-security-policy"]
    [request] = _previews(paperless)
    assert request.url.path == "/api/documents/1/preview/"
    assert request.headers["authorization"].startswith("Token ")  # the user's own token
    assert "token" not in response.text.lower()


async def test_errors_never_break_the_view(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, _ = await _prepared(web, settings, paperless, session_factory)
    paperless.preview = b"<html><script>alert(1)</script></html>"  # not passed on
    unsupported = web.get(_url(instance_id))
    assert (unsupported.status_code, unsupported.json()["detail"]) == (415, "unsupported_format")

    paperless.preview, paperless.preview_status = PDF, 404
    missing = web.get(_url(instance_id))
    assert (missing.status_code, missing.json()["detail"]) == (409, "not_found")

    paperless.preview_status = 403
    denied = web.get(_url(instance_id))
    assert (denied.status_code, denied.json()["detail"]) == (409, "permission_denied")

    paperless.preview_status = 200
    paperless.preview = PDF + b"0" * (64 * 1024 * 1024)  # over the limit
    too_large = web.get(_url(instance_id))
    assert too_large.status_code == 409
    assert web.get(f"{INVOICES}/{instance_id}/1").status_code == 200  # the invoice still loads


async def test_only_own_cached_documents(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, _ = await _prepared(web, settings, paperless, session_factory)
    assert web.get(_url(instance_id, 999)).status_code == 404  # not in the own cache
    assert web.get(_url(uuid.uuid4())).status_code == 404  # same ID, another instance
    assert web.get(f"{INVOICES}/{instance_id}/abc/document").status_code == 422

    # A document the user only transferred is not an invoice of the list: no document here.
    paperless.documents.append({**paperless.documents[1], "id": 77, "document_type": 6})
    await _exported(web, settings, paperless, session_factory, instance_id, 77)
    assert web.get(_url(instance_id, 77)).status_code == 404

    with _client(settings, paperless) as other:
        await _signed_in(other, session_factory)
        assert other.get(_url(instance_id)).status_code == 404  # another user (IDOR)
    with _client(settings, paperless) as anonymous:
        assert anonymous.get(_url(instance_id)).status_code == 401
    assert _previews(paperless) == []


async def test_link_previews_turn_it_off(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id, _ = await _prepared(web, settings, paperless, session_factory)
    async with session_factory() as db:
        await db.execute(text("UPDATE system_settings SET task_preview = 'link'"))
        await db.commit()
    try:
        assert web.get(f"{INVOICES}/{instance_id}/1").json()["preview"] == "link"
        assert web.get(_url(instance_id)).status_code == 404
        assert _previews(paperless) == []
    finally:
        async with session_factory() as db:
            await db.execute(text("UPDATE system_settings SET task_preview = 'thumbnail'"))
            await db.commit()
