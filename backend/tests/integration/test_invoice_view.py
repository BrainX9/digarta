"""Personal columns of the invoice list (0.4.0): per user, validated, resettable."""

import typing
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.api.v1.invoices import InvoiceColumn
from digarta.core.config import Settings
from digarta.invoices import view
from digarta.users.models import Role, User
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import _client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
URL = "/api/v1/invoices/view"


@pytest.fixture
def web(database_url: str) -> Iterator[TestClient]:
    with _client(Settings(database_url=database_url), Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def other(database_url: str) -> Iterator[TestClient]:
    with _client(Settings(database_url=database_url), Clock(datetime.now(UTC))) as client:
        yield client


def _put(web: TestClient, columns: object) -> typing.Any:
    return web.put(URL, json={"columns": columns}, headers=_csrf(web))


def test_columns_match_the_api() -> None:
    assert typing.get_args(InvoiceColumn) == view.COLUMNS
    assert set(view.DEFAULT_COLUMNS) <= set(view.COLUMNS)


async def test_view_per_user(web: TestClient, other: TestClient, session_factory: Factory) -> None:
    me = await _signed_in(web, session_factory)
    await _signed_in(other, session_factory, role=Role.ADMIN)
    first = web.get(URL).json()
    assert first["is_default"] is True
    assert first["columns"] == list(view.DEFAULT_COLUMNS)
    assert "paid_on" in first["available"]

    saved = _put(web, ["amount", "title", "paid_on"])
    assert saved.status_code == 200
    assert (saved.json()["columns"], saved.json()["is_default"]) == (
        ["amount", "title", "paid_on"],
        False,
    )
    assert web.get(URL).json()["columns"] == ["amount", "title", "paid_on"]
    assert other.get(URL).json()["is_default"] is True  # admins included: only their own

    for bad, code in (
        (["title", "title"], "duplicate_column"),
        (["amount"], "title_required"),
    ):
        refused = _put(web, bad)
        assert (refused.status_code, refused.json()["detail"]) == (422, code)
    assert _put(web, ["title", "password_hash"]).status_code == 422
    assert _put(web, "title").status_code == 422
    assert web.put(URL, json={"columns": ["title"]}).status_code == 403  # CSRF
    assert web.get(URL).json()["columns"] == ["amount", "title", "paid_on"]

    assert _put(web, None).json()["is_default"] is True

    # Stored entries from elsewhere (a later version, manual edits) never break the list.
    async with session_factory() as db:
        await db.execute(
            update(User)
            .where(User.id == me.id)
            .values(preferences={"invoice_columns": ["title", "bogus", "title", 3], "x": 1})
        )
        await db.commit()
    assert web.get(URL).json()["columns"] == ["title"]
    async with session_factory() as db:
        await db.execute(
            update(User).where(User.id == me.id).values(preferences={"invoice_columns": "x"})
        )
        await db.commit()
    assert web.get(URL).json()["is_default"] is True
    assert _put(web, ["title"]).json()["columns"] == ["title"]


async def test_unknown_column_in_module(session_factory: Factory, web: TestClient) -> None:
    me = await _signed_in(web, session_factory)
    async with session_factory() as db:
        with pytest.raises(view.ViewError):
            await view.save(db, me.id, ["title", "nope"])
