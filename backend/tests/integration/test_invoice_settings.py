"""Invoice configuration per Paperless-ngx instance (FR-57, ADR-0013)."""

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.api.v1.paperless import get_outbound_client
from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.core.crypto import generate_key
from digarta.core.deps import get_now
from digarta.main import create_app
from digarta.outbound.client import OutboundClient
from digarta.paperless.models import PaperlessConnection, PaperlessMetadata
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_paperless_api import ADMIN, TOKEN, USER, _resolve

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]


class Paperless:
    """Profile check plus POST /api/custom_fields/; records requests."""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []
        self.create_status = 201
        self.answer: object = None

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.method == "POST" and request.url.path == "/api/custom_fields/":
            body = json.loads(request.content)
            answer = self.answer or {
                "id": 42,
                "name": body["name"],
                "data_type": body["data_type"],
                "extra_data": body.get("extra_data"),
            }
            return httpx2.Response(self.create_status, content=json.dumps(answer))
        return httpx2.Response(
            200,
            headers={"X-Version": "3.5.1"},
            content=json.dumps({"user": {"id": 2, "username": "admin"}, "settings": {}}),
        )


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


@pytest.fixture
def paperless() -> Paperless:
    return Paperless()


def _client(settings: Settings, paperless: Paperless) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    app.dependency_overrides[get_outbound_client] = lambda: OutboundClient(
        allowlist=settings.outbound_allowlist,
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(paperless),
    )
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def settings(database_url: str, tmp_path: Path) -> Settings:
    key = tmp_path / "digarta.key"
    key.write_text(generate_key())
    return Settings(
        database_url=database_url, secret_key_file=key, outbound_allowed_private=("paperless",)
    )


@pytest.fixture
def admin(settings: Settings, paperless: Paperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _setup(admin: TestClient, factory: Factory, *, connect: bool = True) -> str:
    await _signed_in(admin, factory, role=Role.ADMIN)
    instance = admin.post(
        ADMIN, json={"name": "Heim", "base_url": "http://paperless:8000"}, headers=_csrf(admin)
    ).json()
    if connect:
        assert admin.put(
            f"{USER}/{instance['id']}/connection", json={"token": TOKEN}, headers=_csrf(admin)
        ).status_code in (200, 201)
        async with factory() as db:
            connection = await db.scalar(select(PaperlessConnection))
            assert connection is not None
            db.add_all(
                PaperlessMetadata(
                    connection_id=connection.id,
                    kind=kind,
                    paperless_id=pid,
                    name=name,
                    details=details,
                )
                for kind, pid, name, details in [
                    ("document_type", 2, "Rechnung", {}),
                    ("document_type", 3, "Mahnung", {}),
                    ("custom_field", 7, "Bezahlt", {"data_type": "boolean"}),
                    (
                        "custom_field",
                        8,
                        "Zahlungsart",
                        {"data_type": "select", "select_options": []},
                    ),
                    ("custom_field", 9, "Betrag", {"data_type": "monetary"}),
                    ("custom_field", 10, "Bezahlt am", {"data_type": "date"}),
                ]
            )
            await db.commit()
    return str(instance["id"])


def _path(instance_id: str) -> str:
    return f"{ADMIN}/{instance_id}/invoice-settings"


FIELDS = {
    "paid": 7,
    "payment_method": 8,
    "amount": 9,
    "paid_on": 10,
    "due_on": 10,
    "task": 7,
    "invoice": None,
}


async def test_configure(admin: TestClient, session_factory: Factory) -> None:
    instance_id = await _setup(admin, session_factory)
    info = admin.get(_path(instance_id)).json()
    assert (info["connected"], info["document_type_ids"], info["only_open"]) == (True, [], True)
    assert [t["name"] for t in info["document_types"]] == ["Mahnung", "Rechnung"]
    assert {f["data_type"] for f in info["custom_fields"]} == {
        "boolean",
        "select",
        "monetary",
        "date",
    }

    saved = admin.put(
        _path(instance_id),
        json={"document_type_ids": [3, 2, 2], "only_open": False, "fields": FIELDS},
        headers=_csrf(admin),
    )
    assert saved.status_code == 200, saved.text
    assert (saved.json()["document_type_ids"], saved.json()["only_open"]) == ([2, 3], False)
    assert saved.json()["fields"] == FIELDS
    assert admin.get(_path(instance_id)).json()["fields"] == FIELDS

    for body, reason in (
        ({"document_type_ids": [99], "fields": {}}, "unknown_document_type"),
        ({"document_type_ids": [2], "fields": {"paid": 9}}, "wrong_field"),
        ({"document_type_ids": [2], "fields": {"amount": 99}}, "wrong_field"),
        ({"document_type_ids": [2], "fields": {"task": 10}}, "wrong_field"),  # a date field
    ):
        refused = admin.put(_path(instance_id), json=body, headers=_csrf(admin))
        assert (refused.status_code, refused.json()["detail"]) == (409, reason)
    assert (
        admin.put(_path(instance_id), json={"document_type_ids": [], "fields": {}}).status_code
        == 403
    )
    async with session_factory() as db:
        actions = list(
            await db.scalars(
                select(AuditEvent.action).where(
                    AuditEvent.object_id == instance_id, AuditEvent.action.like("invoice.%")
                )
            )
        )
    assert actions == ["invoice.settings.update"]


async def test_create_field(
    admin: TestClient, session_factory: Factory, paperless: Paperless
) -> None:
    instance_id = await _setup(admin, session_factory)
    # An existing field of the same name is never created again (0.6.0): map it instead.
    exists = admin.post(f"{_path(instance_id)}/fields/payment_method", headers=_csrf(admin))
    assert (exists.status_code, exists.json()["detail"]) == (409, "field_exists")
    assert not any(r.url.path == "/api/custom_fields/" for r in paperless.requests)
    async with session_factory() as db:
        await db.execute(delete(PaperlessMetadata).where(PaperlessMetadata.kind == "custom_field"))
        await db.commit()
    created = admin.post(f"{_path(instance_id)}/fields/payment_method", headers=_csrf(admin))
    assert created.status_code == 200, created.text
    assert created.json()["fields"]["payment_method"] == 42
    sent = json.loads(paperless.requests[-1].content)
    assert sent["name"] == "Zahlungsart"
    assert [o["label"] for o in sent["extra_data"]["select_options"]] == [
        "Überweisung",
        "Lastschrift",
        "Karte",
        "PayPal",
        "Bar",
    ]
    assert paperless.requests[-1].headers["authorization"] == f"Token {TOKEN}"
    assert any(f["id"] == 42 for f in created.json()["custom_fields"])
    paperless.answer = None
    amount = admin.post(f"{_path(instance_id)}/fields/amount", headers=_csrf(admin)).json()
    assert json.loads(paperless.requests[-1].content)["extra_data"] == {"default_currency": "EUR"}
    assert amount["fields"]["amount"] == 42  # same fake ID: the cache row is reused

    for status_code, reason in ((403, "permission_denied"), (400, "rejected")):
        paperless.create_status = status_code
        refused = admin.post(f"{_path(instance_id)}/fields/paid", headers=_csrf(admin))
        assert (refused.status_code, refused.json()["detail"]) == (409, reason)
    paperless.create_status = 201
    paperless.answer = {"id": 5, "name": "x", "data_type": "string"}
    refused = admin.post(f"{_path(instance_id)}/fields/paid", headers=_csrf(admin))
    assert refused.json()["detail"] == "invalid_response"

    async with session_factory() as db:
        await db.execute(update(PaperlessConnection).values(key_id="00000000"))
        await db.commit()
    assert (
        admin.post(f"{_path(instance_id)}/fields/paid", headers=_csrf(admin)).json()["detail"]
        == "token_unreadable"
    )


async def test_refusals(
    admin: TestClient, settings: Settings, session_factory: Factory, paperless: Paperless
) -> None:
    instance_id = await _setup(admin, session_factory, connect=False)
    info = admin.get(_path(instance_id)).json()
    assert (info["connected"], info["document_types"]) == (False, [])
    responses = [
        admin.put(
            _path(instance_id), json={"document_type_ids": [], "fields": {}}, headers=_csrf(admin)
        ),
        admin.post(f"{_path(instance_id)}/fields/paid", headers=_csrf(admin)),
    ]
    for response in responses:
        assert (response.status_code, response.json()["detail"]) == (409, "not_connected")
    unknown = str(uuid.uuid4())
    assert admin.get(_path(unknown)).status_code == 404
    assert (
        admin.put(
            _path(unknown), json={"document_type_ids": [], "fields": {}}, headers=_csrf(admin)
        ).status_code
        == 404
    )
    assert admin.post(f"{_path(unknown)}/fields/paid", headers=_csrf(admin)).status_code == 404
    assert admin.post(f"{_path(instance_id)}/fields/other", headers=_csrf(admin)).status_code == 422
    with _client(settings, paperless) as user:
        await _signed_in(user, session_factory)
        assert user.get(_path(instance_id)).status_code == 403


async def test_without_key(
    database_url: str, session_factory: Factory, paperless: Paperless, settings: Settings
) -> None:
    with _client(settings, paperless) as admin:
        instance_id = await _setup(admin, session_factory)
    no_key = Settings(database_url=database_url, outbound_allowed_private=("paperless",))
    with _client(no_key, paperless) as admin:
        other = await _signed_in(admin, session_factory, role=Role.ADMIN)
        # another admin without own connection: not_connected comes first
        response = admin.post(f"{_path(instance_id)}/fields/paid", headers=_csrf(admin))
        assert response.json()["detail"] == "not_connected"
        async with session_factory() as db:
            await db.execute(update(PaperlessConnection).values(user_id=other.id))
            await db.commit()
        response = admin.post(f"{_path(instance_id)}/fields/paid", headers=_csrf(admin))
        assert response.json()["detail"] == "encryption_unavailable"


async def test_invoice_field(admin: TestClient, session_factory: Factory) -> None:
    """0.10.0 (ADR-0025): a yes/no field chosen by ID, with any name, never created."""
    instance_id = await _setup(admin, session_factory)
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessMetadata.connection_id))
        db.add_all(
            PaperlessMetadata(
                connection_id=connection,
                kind="custom_field",
                paperless_id=pid,
                name=name,
                details={"data_type": "boolean"},
            )
            for pid, name in ((21, "Zahlungsaufforderung"), (22, "Task"))
        )
        await db.commit()
    body = {"document_type_ids": [], "fields": {"paid": 7, "task": 22, "invoice": 21}}
    saved = admin.put(_path(instance_id), json=body, headers=_csrf(admin))
    assert saved.status_code == 200, saved.text
    assert saved.json()["fields"]["invoice"] == 21
    assert saved.json()["field_problems"] == {}
    assert saved.json()["document_type_ids"] == []  # the field alone is a valid configuration

    for fields, reason in (
        ({"invoice": 9}, "wrong_field"),  # monetary
        ({"invoice": 99}, "wrong_field"),  # unknown ID (a typed-in or foreign ID)
        ({"invoice": 7, "paid": 7}, "same_field"),
        ({"invoice": 22, "task": 22}, "same_field"),
    ):
        refused = admin.put(
            _path(instance_id),
            json={"document_type_ids": [], "fields": fields},
            headers=_csrf(admin),
        )
        assert (refused.status_code, refused.json()["detail"]) == (409, reason)
    for bad in (True, -1, 1.5, "x"):
        refused = admin.put(
            _path(instance_id),
            json={"document_type_ids": [], "fields": {"invoice": bad}},
            headers=_csrf(admin),
        )
        assert refused.status_code in (409, 422)
    assert admin.get(_path(instance_id)).json()["fields"]["invoice"] == 21

    creating = admin.post(f"{_path(instance_id)}/fields/invoice", headers=_csrf(admin))
    assert (creating.status_code, creating.json()["detail"]) == (409, "not_creatable")

    # Renamed in Paperless-ngx: the ID stays, nothing to do.
    async with session_factory() as db:
        await db.execute(
            update(PaperlessMetadata)
            .where(PaperlessMetadata.paperless_id == 21)
            .values(name="Rechnung?")
        )
        await db.commit()
    assert admin.get(_path(instance_id)).json()["field_problems"] == {}
    # Another type, then deleted: the admin sees it, the mapping is kept until changed.
    async with session_factory() as db:
        await db.execute(
            update(PaperlessMetadata)
            .where(PaperlessMetadata.paperless_id == 21)
            .values(details={"data_type": "string"})
        )
        await db.commit()
    assert admin.get(_path(instance_id)).json()["field_problems"] == {"invoice": "wrong_type"}
    async with session_factory() as db:
        await db.execute(delete(PaperlessMetadata).where(PaperlessMetadata.paperless_id == 21))
        await db.commit()
    info = admin.get(_path(instance_id)).json()
    assert info["field_problems"] == {"invoice": "missing"}
    assert info["fields"]["invoice"] == 21
