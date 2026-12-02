"""The personal document queue: own documents only, keyset pagination (#15, FR-12)."""

import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.core.config import Settings
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import UPLOAD, _client, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


@pytest.fixture
def clock() -> Clock:
    from datetime import UTC, datetime

    return Clock(datetime(2026, 12, 2, 11, 0, tzinfo=UTC))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


@pytest.fixture
def web(settings: Settings, clock: Clock) -> Iterator[TestClient]:
    with _client(settings, clock) as client:
        yield client


def _upload(web: TestClient, name: str = "scan.pdf") -> str:
    response = web.post(
        UPLOAD, files={"file": (name, synthetic_pdf(name), "application/pdf")}, headers=_csrf(web)
    )
    assert response.status_code == 202, response.text
    document_id: str = response.json()["id"]
    return document_id


async def test_list_and_detail_show_own_documents(
    web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    assert web.get(DOCS).json() == {"items": [], "next_before": None}
    first, second = _upload(web, "a.pdf"), _upload(web, "b.pdf")

    page = web.get(DOCS).json()
    assert [d["id"] for d in page["items"]] == [second, first]  # newest first
    assert page["next_before"] is None
    item = page["items"][0]
    assert item["filename"] == "b.pdf"
    assert item["state"] == "OCR_PENDING"
    assert item["source"] == "web"
    assert item["kind"] == "pdf"

    detail = web.get(f"{DOCS}/{first}")
    assert detail.status_code == 200
    assert detail.json()["filename"] == "a.pdf"


async def test_keyset_pagination(web: TestClient, session_factory: Factory) -> None:
    await _signed_in(web, session_factory)
    ids = [_upload(web, f"{i}.pdf") for i in range(5)][::-1]  # newest first
    first = web.get(DOCS, params={"limit": 2}).json()
    assert [d["id"] for d in first["items"]] == ids[:2]
    second = web.get(DOCS, params={"limit": 2, "before": first["next_before"]}).json()
    assert [d["id"] for d in second["items"]] == ids[2:4]
    last = web.get(DOCS, params={"limit": 2, "before": second["next_before"]}).json()
    assert [d["id"] for d in last["items"]] == ids[4:]
    assert last["next_before"] is None
    exact = web.get(DOCS, params={"limit": 5}).json()
    assert len(exact["items"]) == 5
    assert exact["next_before"] is None


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 101}, {"before": "not-a-uuid"}, {"limit": "x"}]
)
async def test_invalid_paging_parameters(
    web: TestClient, session_factory: Factory, params: dict[str, str | int]
) -> None:
    await _signed_in(web, session_factory)
    assert web.get(DOCS, params=params).status_code == 422


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_other_users_see_nothing(
    settings: Settings, clock: Clock, web: TestClient, session_factory: Factory, role: Role
) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web)
    with _client(settings, clock) as other:
        await _signed_in(other, session_factory, role=role)
        assert other.get(DOCS).json()["items"] == []
        foreign = other.get(f"{DOCS}/{document_id}")
        unknown = other.get(f"{DOCS}/{uuid.uuid4()}")
        assert foreign.status_code == unknown.status_code == 404
        assert foreign.json() == unknown.json()  # no existence leak
        # A cursor from someone else's list reveals nothing either.
        assert other.get(DOCS, params={"before": str(uuid.uuid7())}).json()["items"] == []


async def test_api_keys_cannot_read_documents(
    settings: Settings, clock: Clock, web: TestClient, session_factory: Factory
) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web)
    headers = {"Authorization": f"Bearer {_create(web)['key']}"}
    with _client(settings, clock) as bare:
        assert bare.get(DOCS, headers=headers).status_code == 401
        assert bare.get(f"{DOCS}/{document_id}", headers=headers).status_code == 401


def test_reading_requires_a_session(web: TestClient) -> None:
    assert web.get(DOCS).status_code == 401
    assert web.get(f"{DOCS}/{uuid.uuid4()}").status_code == 401
