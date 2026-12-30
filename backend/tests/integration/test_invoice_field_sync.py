"""Invoices by type OR by a yes/no invoice field (0.10.0, ADR-0025): sync, list, task view
and upgrade behaviour, against PostgreSQL and a fake Paperless-ngx that filters like 3.5."""

import json
import uuid
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.core.config import Settings
from digarta.invoices.models import InvoiceDocument, InvoiceSettings
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from tests.integration.test_invoices import Paperless as ListingPaperless
from tests.integration.test_invoices import (
    _clean,
    _doc,
    _run,
    _setup,
    key,
    settings,
    web,
)

pytestmark = pytest.mark.integration

__all__ = ["_clean", "key", "settings", "web"]  # fixtures shared with test_invoices

Factory = async_sessionmaker[AsyncSession]
FIELD = 21  # the PO's "Zahlungsaufforderung"; the name never matters


def _marked(value: object) -> dict[str, object]:
    return {"field": FIELD, "value": value}


def _matches(condition: Any, document: dict[str, Any]) -> bool:
    """The subset of Paperless-ngx ``custom_field_query`` DIGARTA sends."""
    if condition[0] in ("AND", "OR"):
        parts = [_matches(c, document) for c in condition[1]]
        return all(parts) if condition[0] == "AND" else any(parts)
    field, operator, expected = condition
    values = {f["field"]: f["value"] for f in document["custom_fields"]}
    if operator == "exists":
        return (field in values) is expected
    if operator == "isnull":
        return (field in values and values[field] is None) is expected
    return field in values and values[field] is expected


class Paperless(ListingPaperless):
    """Filters by document type and custom field query, as a real instance does."""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path != "/api/documents/":
            return super().__call__(request)
        self.requests.append(request)
        params = request.url.params
        found = list(self.documents)
        if "document_type__id__in" in params:
            types = {int(t) for t in params["document_type__id__in"].split(",")}
            found = [d for d in found if d["document_type"] in types]
        if "custom_field_query" in params:
            condition = json.loads(params["custom_field_query"])
            found = [d for d in found if _matches(condition, d)]
        page = int(params["page"])
        chunk = found[(page - 1) * 25 : page * 25]
        return httpx2.Response(200, content=json.dumps({"count": len(found), "results": chunk}))


@pytest.fixture
def paperless() -> Paperless:
    fake = Paperless()
    fake.documents = [
        _doc(1),  # type Rechnung, no invoice field
        _doc(2, document_type=6, custom_fields=[_marked(True), {"field": 9, "value": "EUR5.00"}]),
        _doc(3, document_type=6, custom_fields=[_marked(False)]),
        _doc(4, document_type=6, custom_fields=[_marked(None)]),
        _doc(5, document_type=6, custom_fields=[]),
        _doc(6, custom_fields=[_marked(True), {"field": 7, "value": True}]),  # type AND field
    ]
    return fake


async def _with_field(factory: Factory, *, known: bool = True, data_type: str = "boolean") -> None:
    async with factory() as db:
        await db.execute(update(InvoiceSettings).values(invoice_field_id=FIELD))
        if known:
            connection = await db.scalar(select(PaperlessConnection.id))
            db.add(
                PaperlessMetadata(
                    connection_id=connection,
                    kind="custom_field",
                    paperless_id=FIELD,
                    name="Zahlungsaufforderung",
                    details={"data_type": data_type},
                )
            )
        await db.commit()


def _ids(web: TestClient, query: str = "") -> list[int]:
    return sorted(i["paperless_id"] for i in web.get(f"/api/v1/invoices{query}").json()["items"])


async def test_type_only_is_unchanged_after_the_upgrade(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    """Settings from before 0.10.0 have no invoice field: exactly the type query as before."""
    await _setup(web, settings, paperless, session_factory)
    await _run(session_factory, settings, paperless)
    assert _ids(web) == [1, 6]
    queries = [r.url.params for r in paperless.requests if r.url.path == "/api/documents/"]
    assert all("custom_field_query" not in q for q in queries)


async def test_type_or_field_without_duplicates(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    await _setup(web, settings, paperless, session_factory)
    await _with_field(session_factory)
    await _run(session_factory, settings, paperless)
    assert _ids(web) == [1, 2, 6]  # no, empty and missing never count as yes
    listing = web.get("/api/v1/invoices").json()
    assert listing["total"] == 3  # document 6 matches twice and is listed once
    async with session_factory() as db:
        rows = list(await db.scalars(select(InvoiceDocument.paperless_id)))
    assert sorted(rows) == [1, 2, 6]
    by_id = {i["paperless_id"]: i for i in listing["items"]}
    assert by_id[2]["amount"] == "EUR5.00"  # payment details of a field invoice are read
    assert by_id[6]["paid"] is True

    # Field only (no type chosen): the field alone finds invoices.
    async with session_factory() as db:
        await db.execute(update(InvoiceSettings).values(document_type_ids=[]))
        await db.commit()
    await _run(session_factory, settings, paperless)
    assert _ids(web) == [2, 6]


async def test_changes_in_paperless_and_open_only(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    await _setup(web, settings, paperless, session_factory, only_open=True)
    await _with_field(session_factory)
    await _run(session_factory, settings, paperless)
    assert _ids(web) == [1, 2]  # 6 is paid; open only applies to field invoices too
    field_query = [
        json.loads(r.url.params["custom_field_query"])
        for r in paperless.requests
        if str(FIELD) in r.url.params.get("custom_field_query", "")
    ]
    assert field_query[-1][0] == "AND"

    # Set to no in Paperless-ngx: gone with the next sync; its payment data stays there.
    paperless.documents[1]["custom_fields"][0]["value"] = False
    paperless.documents[2]["custom_fields"][0]["value"] = True
    await _run(session_factory, settings, paperless)
    assert _ids(web) == [1, 3]
    assert paperless.documents[1]["custom_fields"][1] == {"field": 9, "value": "EUR5.00"}


async def test_unknown_field_keeps_the_sync_working(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    """Deleted in Paperless-ngx or not visible to the user's token: invoices by type only."""
    await _setup(web, settings, paperless, session_factory)
    await _with_field(session_factory, known=False)
    await _run(session_factory, settings, paperless)
    listing = web.get("/api/v1/invoices").json()
    assert listing["syncs"][0]["error_code"] is None
    assert _ids(web) == [1, 6]
    sent = [r.url.params.get("custom_field_query", "") for r in paperless.requests]
    assert not any(str(FIELD) in q for q in sent)

    async with session_factory() as db:
        await db.execute(delete(PaperlessMetadata).where(PaperlessMetadata.paperless_id == FIELD))
        await db.commit()
    await _with_field(session_factory, data_type="string")  # now a text field
    await _run(session_factory, settings, paperless)
    assert _ids(web) == [1, 6]


async def test_task_view_knows_field_invoices(
    web: TestClient, settings: Settings, paperless: Paperless, session_factory: Factory
) -> None:
    instance_id = await _setup(web, settings, paperless, session_factory)
    await _with_field(session_factory)
    await _run(session_factory, settings, paperless)
    tasks = web.get("/api/v1/tasks").json()
    kinds = {i["paperless_id"]: i["kind"] for i in tasks["items"]}
    assert kinds.get(2) == "invoice"  # an open invoice by field shows like one by type
    assert 3 not in kinds
    assert uuid.UUID(instance_id)
