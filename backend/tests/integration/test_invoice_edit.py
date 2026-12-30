"""Editing an invoice and writing it back (FR-59, ADR-0013) against a fake Paperless-ngx."""

import json
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.core.crypto import generate_key
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_invoices import Paperless, _client, _doc, _run, _setup

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DETAIL = re.compile(r"^/api/documents/(\d+)/$")


class EditablePaperless(Paperless):
    """Adds GET and PATCH of single documents; PATCH replaces custom_fields like 3.5.1."""

    def __init__(self) -> None:
        super().__init__()
        self.documents = [_doc(1), _doc(2)]
        self.patch_status = 200
        self.detail_status = 200
        self.modified = "2026-12-01T10:00:00.123456Z"

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        match = DETAIL.match(request.url.path)
        if match is None:
            return super().__call__(request)
        self.requests.append(request)
        if self.detail_status != 200:
            return httpx2.Response(self.detail_status)
        doc = next(d for d in self.documents if d["id"] == int(match[1]))
        if request.method == "PATCH":
            if self.patch_status != 200:
                return httpx2.Response(self.patch_status)
            body = json.loads(request.content)
            doc["custom_fields"] = body["custom_fields"]
            if "correspondent" in body:
                doc["correspondent"] = body["correspondent"]
            self.modified = "2026-12-04T09:30:00.000001Z"
        doc["modified"] = self.modified
        return httpx2.Response(200, content=json.dumps(doc))


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    key = tmp_path / "digarta.key"
    key.write_text(generate_key())
    return Settings(
        database_url=database_url, secret_key_file=key, outbound_allowed_private=("paperless",)
    )


@pytest.fixture
def paperless() -> EditablePaperless:
    return EditablePaperless()


@pytest.fixture
def web(settings: Settings, paperless: EditablePaperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _ready(
    web: TestClient, settings: Settings, paperless: Paperless, factory: Factory
) -> str:
    instance_id = await _setup(web, settings, paperless, factory)
    async with factory() as db:
        connection_id = await db.scalar(select(PaperlessConnection.id))
        assert connection_id is not None
        db.add_all(
            PaperlessMetadata(
                connection_id=connection_id, kind=kind, paperless_id=pid, name=name, details=details
            )
            for kind, pid, name, details in [
                ("correspondent", 5, "Stadtwerke", {}),
                ("custom_field", 7, "Bezahlt", {"data_type": "boolean"}),
                ("custom_field", 9, "Betrag", {"data_type": "monetary"}),
                ("custom_field", 10, "Bezahlt am", {"data_type": "date"}),
                ("custom_field", 11, "Notiz", {"data_type": "string"}),
            ]
        )
        await db.execute(update(PaperlessConnection).values(metadata_refreshed_at=text("now()")))
        await db.commit()
    await _run(factory, settings, paperless)
    return instance_id


def _url(instance_id: str, paperless_id: int = 1) -> str:
    return f"/api/v1/invoices/{instance_id}/{paperless_id}"


async def test_load_and_save(
    web: TestClient,
    settings: Settings,
    paperless: EditablePaperless,
    session_factory: Factory,
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    detail = web.get(_url(instance_id)).json()
    assert (detail["title"], detail["correspondent"]) == ("Rechnung 1", 1)
    assert detail["single_instance"] is True
    assert detail["invoice_fields"] == {
        "paid": 7,
        "payment_method": 8,
        "amount": 9,
        "paid_on": 10,
        "due_on": None,
        "task": None,
        "invoice": None,
    }
    assert {d["id"]: d["data_type"] for d in detail["field_definitions"]}[9] == "monetary"
    method = next(d for d in detail["field_definitions"] if d["id"] == 8)
    assert method["options"] == [{"id": "o1", "label": "Bar"}]
    assert {c["name"] for c in detail["correspondents"]} == {"Musterbank AG", "Stadtwerke"}

    saved = web.put(
        _url(instance_id),
        json={
            "modified": detail["modified"],
            "correspondent": 5,
            "custom_fields": [
                {"field": 7, "value": True},
                {"field": 10, "value": "2026-12-03"},
                {"field": 11, "value": "neu"},
            ],
        },
        headers=_csrf(web),
    )
    assert saved.status_code == 200, saved.text
    patch = json.loads(paperless.requests[-1].content)
    # every existing field was sent again; the edit wins; correspondent changed
    assert patch == {
        "correspondent": 5,
        "custom_fields": [
            {"field": 7, "value": True},
            {"field": 8, "value": "o1"},
            {"field": 9, "value": "EUR12.50"},
            {"field": 10, "value": "2026-12-03"},
            {"field": 11, "value": "neu"},
        ],
    }
    assert saved.json()["modified"] == "2026-12-04T09:30:00.000001Z"
    listed = web.get("/api/v1/invoices?paid=paid").json()["items"]
    assert sorted(i["paperless_id"] for i in listed) == [1, 2]  # the cache was updated at once
    async with session_factory() as db:
        event = await db.scalar(select(AuditEvent).where(AuditEvent.action == "invoice.update"))
    assert event is not None
    assert event.details == {"count": 4}
    assert "EUR" not in json.dumps(event.details)


async def test_conflict_and_validation(
    web: TestClient,
    settings: Settings,
    paperless: EditablePaperless,
    session_factory: Factory,
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    detail = web.get(_url(instance_id)).json()
    paperless.modified = "2026-12-04T08:00:00Z"  # changed in Paperless meanwhile
    conflict = web.put(
        _url(instance_id),
        json={"modified": detail["modified"], "correspondent": 1, "custom_fields": []},
        headers=_csrf(web),
    )
    assert (conflict.status_code, conflict.json()["detail"]) == (409, "conflict")
    assert not any(r.method == "PATCH" for r in paperless.requests)

    invalid = web.put(
        _url(instance_id),
        json={
            "modified": "2026-12-04T08:00:00Z",
            "correspondent": 99,
            "custom_fields": [{"field": 9, "value": "12,50"}, {"field": 12, "value": 1}],
        },
        headers=_csrf(web),
    )
    assert invalid.status_code == 409
    assert invalid.json()["detail"]["code"] == "invalid_metadata"
    assert {e["code"] for e in invalid.json()["detail"]["errors"]} == {
        "unknown_correspondent",
        "invalid_amount",
        "unknown_custom_field",
    }

    paperless.patch_status = 400
    rejected = web.put(  # a real change: nothing unchanged is ever sent (0.6.5)
        _url(instance_id),
        json={"modified": "2026-12-04T08:00:00Z", "correspondent": 5, "custom_fields": []},
        headers=_csrf(web),
    )
    assert rejected.json()["detail"] == "rejected"


async def test_access_and_errors(
    web: TestClient,
    settings: Settings,
    paperless: EditablePaperless,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    assert web.get(_url(instance_id, 99)).status_code == 404  # not an invoice in the cache
    assert web.get(_url(str(uuid.uuid4()))).status_code == 404
    assert (
        web.put(_url(instance_id), json={"modified": "x", "custom_fields": []}).status_code == 403
    )
    for role in (Role.USER, Role.ADMIN):
        with _client(settings, paperless) as other:
            await _signed_in(other, session_factory, role=role)
            assert other.get(_url(instance_id)).status_code == 404
            assert (
                other.put(
                    _url(instance_id),
                    json={"modified": "x", "custom_fields": []},
                    headers=_csrf(other),
                ).status_code
                == 404
            )

    paperless.documents[0]["id"] = 1
    from digarta.invoices import editing

    async def odd(*_: Any, **__: Any) -> Any:
        return {"id": 1, "title": "t"}, "3.5.1"  # no modified

    monkeypatch.setattr(editing, "get_json", odd)
    assert web.get(_url(instance_id)).json()["detail"] == "invalid_response"
    monkeypatch.undo()

    async def broken_patch(*_: Any, **__: Any) -> Any:
        return {"id": 1}

    detail = web.get(_url(instance_id)).json()
    monkeypatch.setattr(editing, "send_json", broken_patch)
    bad = web.put(
        _url(instance_id),
        json={"modified": detail["modified"], "correspondent": 5, "custom_fields": []},
        headers=_csrf(web),
    )
    assert bad.json()["detail"] == "invalid_response"
    monkeypatch.undo()

    paperless.status = 401  # the list endpoint; the detail uses the same fake: token rejected
    async with session_factory() as db:
        await db.execute(update(PaperlessConnection).values(metadata_refreshed_at=None))
        await db.commit()
    unavailable = web.put(
        _url(instance_id),
        json={"modified": detail["modified"], "correspondent": 1, "custom_fields": []},
        headers=_csrf(web),
    )
    assert unavailable.json()["detail"] == "metadata_unavailable"

    async with session_factory() as db:
        await db.execute(update(PaperlessConnection).values(key_id="00000000"))
        await db.commit()
    assert web.get(_url(instance_id)).json()["detail"] == "token_unreadable"


async def test_detail_errors_from_paperless(
    web: TestClient,
    settings: Settings,
    paperless: EditablePaperless,
    session_factory: Factory,
    database_url: str,
) -> None:
    instance_id = await _ready(web, settings, paperless, session_factory)
    paperless.detail_status = 403
    assert web.get(_url(instance_id)).json()["detail"] == "permission_denied"
    paperless.detail_status = 200
    no_key = Settings(database_url=database_url, outbound_allowed_private=("paperless",))
    with _client(no_key, paperless) as keyless:
        async with session_factory() as db:
            owner = await db.scalar(select(PaperlessConnection.user_id))
        assert owner is not None
        from tests.integration.test_auth_api import _login

        assert _login(keyless, await _username(session_factory, owner)) == 200
        assert keyless.get(_url(instance_id)).json()["detail"] == "encryption_unavailable"


async def _username(factory: Factory, user_id: uuid.UUID) -> str:
    from digarta.users.models import User

    async with factory() as db:
        return (await db.get_one(User, user_id)).username
