"""Export against a real Paperless-ngx 3.5.1 (#29 acceptance criteria, ADR-0007).

- COMPLETED only after Paperless-ngx reports success, with the approved metadata applied;
- a duplicate is completed as ``already_present``;
- an interruption right after the upload never leads to a second upload.
"""

import asyncio
import hashlib
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.api.v1.paperless import get_outbound_client
from digarta.core.config import Settings
from digarta.core.crypto import SecretBox, generate_key, read_key_file
from digarta.core.deps import get_now
from digarta.documents import export as export_module
from digarta.ingestion.models import Document
from digarta.invoices import sync as invoice_sync
from digarta.invoices.models import InvoiceSettings
from digarta.invoices.notes import parse_notes
from digarta.main import create_app
from digarta.paperless import cache
from digarta.paperless.api import (
    MAX_DOCUMENT_BYTES,
    current_user_id,
    get_file,
    get_image,
    get_json,
    image_type,
    is_pdf,
    send_json,
)
from digarta.paperless.models import PaperlessConnection, PaperlessInstance
from digarta.paperless.tags import ensure_tag
from digarta.paperless.upload import upload as real_upload
from digarta.storage.layout import StorageLayout
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import UPLOAD, synthetic_pdf
from tests.paperless.conftest import Paperless

pytestmark = [pytest.mark.integration, pytest.mark.paperless]

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
DONE = {"COMPLETED", "FAILED", "APPROVED"}


@pytest.fixture(scope="module")
def setup_paperless(paperless: Paperless) -> dict[str, Any]:
    """Synthetic metadata in Paperless-ngx; returns their IDs."""
    ids = {
        "correspondent": paperless.api("POST", "correspondents/", {"name": "Musterbank"})["id"],
        "document_type": paperless.api("POST", "document_types/", {"name": "Rechnung"})["id"],
        "tag": paperless.api("POST", "tags/", {"name": "Steuer 2026"})["id"],
        "amount": paperless.api(
            "POST", "custom_fields/", {"name": "Betrag", "data_type": "monetary"}
        )["id"],
    }
    status = paperless.api(
        "POST",
        "custom_fields/",
        {
            "name": "Status",
            "data_type": "select",
            "extra_data": {"select_options": [{"label": "Offen"}, {"label": "Bezahlt"}]},
        },
    )
    ids["status"] = status["id"]
    ids["open"] = status["extra_data"]["select_options"][0]["id"]
    return ids


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "digarta.key"
    path.write_text(generate_key())
    return path


@pytest.fixture
def settings(database_url: str, key_file: Path, paperless: Paperless) -> Settings:
    return Settings(
        database_url=database_url,
        secret_key_file=key_file,
        outbound_allowed_private=(paperless.address,),
    )


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))
        await connection.execute(text("DELETE FROM paperless_check_throttle"))
        await connection.execute(text("DELETE FROM paperless_instances"))


def _client(settings: Settings, paperless: Paperless) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: Clock(datetime.now(UTC)).now
    app.dependency_overrides[get_outbound_client] = paperless.client
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def web(settings: Settings, paperless: Paperless) -> Iterator[TestClient]:
    with _client(settings, paperless) as client:
        yield client


async def _connected_user(
    web: TestClient, factory: Factory, paperless: Paperless, box: SecretBox
) -> uuid.UUID:
    """A user connected (token checked by DIGARTA) with a filled metadata cache."""
    user = await _signed_in(web, factory)
    async with factory() as db:
        instance = await db.scalar(select(PaperlessInstance))
        if instance is None:
            instance = PaperlessInstance(
                id=uuid.uuid7(), name="Paperless", base_url=paperless.base_url
            )
            db.add(instance)
            await db.commit()
        instance_id = instance.id
    saved = web.put(
        f"/api/v1/paperless/instances/{instance_id}/connection",
        json={"token": paperless.token},
        headers=_csrf(web),
    )
    assert saved.status_code == 200, saved.text
    async with factory() as db:
        connection = await db.scalar(
            select(PaperlessConnection).where(PaperlessConnection.user_id == user.id)
        )
        assert connection is not None
        connection_id = connection.id
    await cache.refresh(factory, connection_id, box=box, client=paperless.client())
    return instance_id


async def _approved(
    web: TestClient, factory: Factory, instance_id: uuid.UUID, pdf: bytes, ids: dict[str, Any]
) -> str:
    response = web.post(
        UPLOAD, files={"file": ("rechnung.pdf", pdf, "application/pdf")}, headers=_csrf(web)
    )
    document_id: str = response.json()["id"]
    async with factory() as db:  # processing is covered elsewhere
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="READY_FOR_ANALYSIS")
        )
        await db.commit()
    content = {
        "instance_id": str(instance_id),
        "title": "Rechnung Musterbank November",
        "created": "2026-11-30",
        "correspondent": ids["correspondent"],
        "document_type": ids["document_type"],
        "tags": [ids["tag"]],
        "archive_serial_number": 4711 + int(uuid.uuid4().int % 1000),
        "custom_fields": [
            {"field": ids["amount"], "value": "EUR12.50"},
            {"field": ids["status"], "value": ids["open"]},
        ],
    }
    saved = web.post(
        f"{DOCS}/{document_id}/revisions",
        json={"base_revision": 0, "content": content},
        headers=_csrf(web),
    )
    assert saved.status_code == 201, saved.text
    assert (
        web.post(f"{DOCS}/{document_id}/approval", json={"revision": 1}, headers=_csrf(web)).json()[
            "state"
        ]
        == "APPROVED"
    )
    assert web.post(f"{DOCS}/{document_id}/export", headers=_csrf(web)).status_code == 202
    return document_id


async def _run(runner: export_module.ExportRunner, document_id: str) -> Document:
    """Run the export steps like the worker, but without waiting minutes between them."""
    for _ in range(120):
        try:
            delay = await runner.run(uuid.UUID(document_id))
        except SystemExit:
            delay = 0
        if delay is None:
            break
        await asyncio.sleep(min(delay, 2))
    async with runner.factory() as db:
        return await db.get_one(Document, uuid.UUID(document_id))


@pytest.fixture
def runner(
    session_factory: Factory, key_file: Path, paperless: Paperless, data_dir: Path
) -> export_module.ExportRunner:
    return export_module.ExportRunner(
        factory=session_factory,
        box=read_key_file(key_file),
        client=paperless.client(),
        layout=StorageLayout(data_dir),
    )


async def test_export_applies_the_approved_metadata(
    web: TestClient,
    session_factory: Factory,
    paperless: Paperless,
    setup_paperless: dict[str, Any],
    runner: export_module.ExportRunner,
) -> None:
    assert runner.box is not None
    instance_id = await _connected_user(web, session_factory, paperless, runner.box)
    document_id = await _approved(
        web, session_factory, instance_id, synthetic_pdf("export"), setup_paperless
    )
    document = await _run(runner, document_id)
    assert (document.state, document.export_result) == ("COMPLETED", "created")
    stored = paperless.api("GET", f"documents/{document.paperless_document_id}/")
    ids = setup_paperless
    assert stored["title"] == "Rechnung Musterbank November"
    assert stored["created"] == "2026-11-30"
    assert (stored["correspondent"], stored["document_type"]) == (
        ids["correspondent"],
        ids["document_type"],
    )
    assert stored["tags"] == [ids["tag"]]
    assert stored["archive_serial_number"] >= 4711
    values = {item["field"]: item["value"] for item in stored["custom_fields"]}
    assert values == {ids["amount"]: "EUR12.50", ids["status"]: ids["open"]}
    assert stored["original_file_name"].endswith(".pdf")

    # 0.6.5: the task detail view's thumbnail request works against the real API.
    thumbnail = await get_image(
        paperless.client(),
        paperless.base_url,
        f"documents/{document.paperless_document_id}/thumb/",
        paperless.token,
    )
    assert image_type(thumbnail) in {"image/webp", "image/png", "image/jpeg"}

    # 0.6.5: notes as the task detail view uses them (create as Markdown, list, delete by ID).
    client, base, token = paperless.client(), paperless.base_url, paperless.token
    path = f"documents/{document.paperless_document_id}/notes/"
    created = parse_notes(
        await send_json(
            client, base, "POST", path, token, {"note": "**Bitte**", "format": "markdown"}
        ),
        None,
    )
    [note] = created
    assert (note.text, note.markdown) == ("**Bitte**", True)
    assert note.author_id == await current_user_id(client, base, token)
    listed, _ = await get_json(client, base, path, token)
    assert [n.id for n in parse_notes(listed, None)] == [note.id]
    left = await send_json(client, base, "DELETE", path, token, None, params={"id": note.id})
    assert parse_notes(left, None) == []

    # 0.7.0: the default tag is created once, without owner and automatic matching, then reused.
    async with session_factory() as db:
        first = await ensure_tag(
            db, client, instance_id=uuid.uuid4(), base_url=base, token=token, name="DIGARTA Test"
        )
        await db.commit()
    async with session_factory() as db:
        again = await ensure_tag(
            db, client, instance_id=uuid.uuid4(), base_url=base, token=token, name="digarta test"
        )
        await db.commit()
    assert again == first
    created = paperless.api("GET", f"tags/{first}/")
    assert (created["name"], created["owner"], created["matching_algorithm"]) == (
        "DIGARTA Test",
        None,
        0,
    )

    # 0.10.0 (ADR-0025): the invoice document and the invoice field against the real API.
    number = document.paperless_document_id
    assert number is not None
    pdf = await get_file(
        client, base, f"documents/{number}/preview/", token, max_bytes=MAX_DOCUMENT_BYTES
    )
    assert is_pdf(pdf)
    marked = paperless.api(
        "POST", "custom_fields/", {"name": "Zahlungsaufforderung", "data_type": "boolean"}
    )["id"]
    paid = paperless.api("POST", "custom_fields/", {"name": "Bezahlt", "data_type": "boolean"})[
        "id"
    ]
    kept = [
        {"field": ids["amount"], "value": "EUR12.50"},
        {"field": ids["status"], "value": ids["open"]},
    ]

    def mark(invoice: object, is_paid: object) -> None:
        paperless.api(
            "PATCH",
            f"documents/{number}/",
            {
                "custom_fields": [
                    *kept,
                    {"field": marked, "value": invoice},
                    {"field": paid, "value": is_paid},
                ]
            },
        )

    open_by_field = InvoiceSettings(
        document_type_ids=[],
        only_open=True,
        paid_field_id=paid,
        task_field_id=None,
        invoice_field_id=marked,
    )

    async def found() -> list[object]:
        result = await invoice_sync.fetch(client, base, token, open_by_field)
        return [item["paperless_id"] for item in result.items]

    mark(True, False)
    assert await found() == [number]  # nested AND/OR is accepted and filters
    mark(True, None)
    assert await found() == [number]  # an empty paid field is open
    mark(True, True)
    assert await found() == []  # paid
    mark(False, False)
    assert await found() == []  # no is never an invoice
    mark(None, False)
    assert await found() == []  # neither is an empty value


async def test_duplicate_is_completed_as_already_present(
    settings: Settings,
    session_factory: Factory,
    paperless: Paperless,
    setup_paperless: dict[str, Any],
    runner: export_module.ExportRunner,
) -> None:
    assert runner.box is not None
    pdf = synthetic_pdf("duplicate")
    results = []
    for _ in range(2):  # two DIGARTA users with the same file and the same Paperless account
        with _client(settings, paperless) as web:
            instance_id = await _connected_user(web, session_factory, paperless, runner.box)
            document_id = await _approved(web, session_factory, instance_id, pdf, setup_paperless)
            results.append(await _run(runner, document_id))
    first, second = results
    assert (first.state, first.export_result) == ("COMPLETED", "created")
    assert (second.state, second.export_result) == ("COMPLETED", "already_present")
    assert second.paperless_document_id == first.paperless_document_id


async def test_interruption_after_the_upload_is_reconciled_without_a_second_upload(
    web: TestClient,
    session_factory: Factory,
    paperless: Paperless,
    setup_paperless: dict[str, Any],
    runner: export_module.ExportRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert runner.box is not None
    instance_id = await _connected_user(web, session_factory, paperless, runner.box)
    pdf = synthetic_pdf("interrupted")
    document_id = await _approved(web, session_factory, instance_id, pdf, setup_paperless)
    uploads = 0

    async def upload_then_die(*args: Any, **kwargs: Any) -> str:
        nonlocal uploads
        uploads += 1
        await real_upload(*args, **kwargs)
        raise SystemExit("worker killed after the upload")

    monkeypatch.setattr(export_module, "upload", upload_then_die)
    document = await _run(runner, document_id)
    assert (document.state, document.export_result) == ("COMPLETED", "found_by_checksum")
    assert uploads == 1
    checksum = hashlib.sha256(pdf).hexdigest()
    found = paperless.api("GET", f"documents/?checksum__iexact={checksum}")
    assert found["count"] == 1
    assert found["results"][0]["id"] == document.paperless_document_id


async def test_rejected_metadata_fails_without_storing(
    web: TestClient,
    session_factory: Factory,
    paperless: Paperless,
    setup_paperless: dict[str, Any],
    runner: export_module.ExportRunner,
) -> None:
    assert runner.box is not None
    instance_id = await _connected_user(web, session_factory, paperless, runner.box)
    tag = paperless.api("POST", "tags/", {"name": f"Vergänglich {uuid.uuid4().hex[:6]}"})
    async with session_factory() as db:
        connection = await db.scalar(select(PaperlessConnection))
        assert connection is not None
    await cache.refresh(session_factory, connection.id, box=runner.box, client=paperless.client())
    ids = {**setup_paperless, "tag": tag["id"]}
    pdf = synthetic_pdf("rejected")
    document_id = await _approved(web, session_factory, instance_id, pdf, ids)
    paperless.api("DELETE", f"tags/{tag['id']}/")  # deleted after the approval
    document = await _run(runner, document_id)
    assert (document.state, document.error_code) == ("FAILED", "paperless_rejected")
    checksum = hashlib.sha256(pdf).hexdigest()
    assert paperless.api("GET", f"documents/?checksum__iexact={checksum}")["count"] == 0
