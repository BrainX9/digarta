"""E-mail processing and attachment take-over end to end against PostgreSQL (#22, ADR-0010)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings, get_settings
from digarta.ingestion import attachments as attachments_module
from digarta.ingestion.models import Document
from digarta.jobs.worker import run_workers
from digarta.users.models import Role
from tests.emails import as_bytes, forwarded, message, with_pdf
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import UPLOAD, _client

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("UPDATE email_attachments SET child_document_id = NULL"))
        await connection.execute(text("DELETE FROM documents WHERE parent_id IS NOT NULL"))
        await connection.execute(text("DELETE FROM documents"))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    # Real time: the worker's maintenance jobs use the wall clock.
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


async def _drain() -> None:
    await run_workers(get_settings(), wait=False)


def _upload(web: TestClient, data: bytes, name: str = "mail.eml") -> str:
    response = web.post(UPLOAD, files={"file": (name, data, "message/rfc822")}, headers=_csrf(web))
    assert response.status_code == 201, response.text
    document_id: str = response.json()["id"]
    return document_id


def _mail() -> bytes:
    msg = with_pdf(message(), "rechnung.pdf", "Invoice")
    msg.add_attachment(
        b"\x89PNG\r\n\x1a\n" + b"0" * 64, maintype="image", subtype="png", filename="logo.png"
    )
    return as_bytes(forwarded(msg))


async def _processed_mail(web: TestClient, factory: Factory, data: bytes | None = None) -> str:
    await _signed_in(web, factory)
    document_id = _upload(web, data or _mail())
    await _drain()
    assert web.get(f"{DOCS}/{document_id}").json()["state"] == "READY_FOR_ANALYSIS"
    return document_id


def _import(web: TestClient, document_id: str, position: int = 1) -> Any:
    return web.post(f"{DOCS}/{document_id}/attachments/{position}/import", headers=_csrf(web))


async def test_email_becomes_a_body_document_with_attachments(
    web: TestClient, session_factory: Factory, engine: AsyncEngine, data_dir: Path
) -> None:
    document_id = await _processed_mail(web, session_factory)
    derived = data_dir / "derived" / uuid.UUID(document_id).hex[-2:] / document_id
    assert sorted(p.name for p in derived.iterdir()) == ["attachment-1.pdf", "body.pdf"]
    async with engine.connect() as connection:
        body = await connection.scalar(
            text("SELECT text FROM document_texts WHERE document_id = :id AND page = 1"),
            {"id": document_id},
        )
    assert "Subject: Fwd: forwarded" in body
    assert "Forwarded message" in body
    assert web.get(f"{DOCS}/{document_id}/attachments").json() == [
        {
            "position": 1,
            "filename": "rechnung.pdf",
            "content_type": "application/pdf",
            "size_bytes": (derived / "attachment-1.pdf").stat().st_size,
            "supported": True,
            "child_document_id": None,
        },
        {
            "position": 2,
            "filename": "logo.png",
            "content_type": "image/png",
            "size_bytes": 72,
            "supported": False,
            "child_document_id": None,
        },
    ]


async def test_pdf_attachment_becomes_a_processed_child_document(
    web: TestClient, session_factory: Factory
) -> None:
    document_id = await _processed_mail(web, session_factory)
    response = _import(web, document_id)
    assert response.status_code == 202, response.text
    child = response.json()
    assert (child["parent_id"], child["source"], child["kind"], child["state"]) == (
        document_id,
        "email",
        "pdf",
        "OCR_PENDING",
    )
    assert child["filename"] == "rechnung.pdf"
    await _drain()
    assert web.get(f"{DOCS}/{child['id']}").json()["state"] == "READY_FOR_ANALYSIS"
    listed = web.get(f"{DOCS}/{document_id}/attachments").json()
    assert listed[0]["child_document_id"] == child["id"]
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "document.attachment_import")
        )
    assert event is not None
    assert event.object_id == child["id"]

    again = _import(web, document_id)
    assert again.status_code == 409
    assert again.json() == {"detail": "already_imported", "document_id": child["id"]}


async def test_reprocessing_keeps_the_link_to_child_documents(
    web: TestClient, session_factory: Factory
) -> None:
    from digarta.documents import tasks
    from digarta.documents.service import change_state
    from digarta.ingestion.models import DocumentState

    document_id = await _processed_mail(web, session_factory)
    child = _import(web, document_id).json()["id"]
    async with session_factory() as db:
        mail = await db.get_one(Document, uuid.UUID(document_id))
        mail.state = DocumentState.OCR_PENDING.value  # simulate a retry of processing
        await db.commit()
        change_state(mail, DocumentState.OCR_PROCESSING, now=datetime.now(UTC))
        await db.commit()
    context = type(
        "C",
        (),
        {
            "job": type("J", (), {"attempts": 0})(),
            "additional_context": {"session_factory": session_factory},
        },
    )()
    await tasks.process_document.func(context, document_id=document_id)
    assert web.get(f"{DOCS}/{document_id}/attachments").json()[0]["child_document_id"] == child


async def test_conflicts(web: TestClient, session_factory: Factory) -> None:
    document_id = await _processed_mail(web, session_factory)
    unsupported = _import(web, document_id, 2)
    assert unsupported.status_code == 409
    assert unsupported.json()["detail"] == "unsupported"
    assert _import(web, document_id, 3).status_code == 404
    assert _import(web, str(uuid.uuid4())).status_code == 404
    assert web.post(f"{DOCS}/{document_id}/attachments/1/import").status_code == 403  # CSRF
    assert (
        web.post(f"{DOCS}/{document_id}/attachments/0/import", headers=_csrf(web)).status_code
        == 422
    )


async def test_duplicate_of_an_uploaded_file(web: TestClient, session_factory: Factory) -> None:
    from tests.pdfs import text_pdf

    pdf = text_pdf("Invoice synthetic attachment page with enough text.")
    msg = message()
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename="same.pdf")
    document_id = await _processed_mail(web, session_factory, as_bytes(msg))
    direct = web.post(
        UPLOAD, files={"file": ("same.pdf", pdf, "application/pdf")}, headers=_csrf(web)
    ).json()["id"]
    response = _import(web, document_id)
    assert response.status_code == 409
    assert response.json() == {"detail": "duplicate", "document_id": direct}


async def test_not_ready_before_processing(web: TestClient, session_factory: Factory) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web, _mail())
    response = _import(web, document_id)
    assert response.status_code == 409
    assert response.json()["detail"] == "not_ready"


async def test_pdf_documents_have_no_attachments(web: TestClient, session_factory: Factory) -> None:
    from tests.integration.test_upload_api import synthetic_pdf

    await _signed_in(web, session_factory)
    response = web.post(
        UPLOAD, files={"file": ("a.pdf", synthetic_pdf(), "application/pdf")}, headers=_csrf(web)
    )
    pdf_id = response.json()["id"]
    assert web.get(f"{DOCS}/{pdf_id}/attachments").status_code == 404
    assert _import(web, pdf_id).status_code == 404


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_other_users_cannot_list_or_import(
    settings: Settings, web: TestClient, session_factory: Factory, role: Role
) -> None:
    document_id = await _processed_mail(web, session_factory)
    with _client(settings, Clock(datetime.now(UTC))) as other:
        await _signed_in(other, session_factory, role=role)
        assert other.get(f"{DOCS}/{document_id}/attachments").status_code == 404
        assert _import(other, document_id).status_code == 404
    assert web.get(f"{DOCS}/{document_id}/attachments").json()[0]["child_document_id"] is None


@pytest.mark.parametrize("damage", ["missing", "changed"])
async def test_unavailable_derived_copy(
    web: TestClient, session_factory: Factory, data_dir: Path, damage: str
) -> None:
    document_id = await _processed_mail(web, session_factory)
    copy = data_dir / "derived" / uuid.UUID(document_id).hex[-2:] / document_id / "attachment-1.pdf"
    if damage == "missing":
        copy.unlink()
    else:
        copy.write_bytes(b"%PDF-1.7 changed")
    response = _import(web, document_id)
    assert response.status_code == 409
    assert response.json()["detail"] == "unavailable"
    originals = [p for p in (data_dir / "originals").rglob("*.pdf")]
    assert originals == []  # the partial child original was removed


async def test_concurrent_duplicate_is_caught(
    web: TestClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.pdfs import text_pdf

    pdf = text_pdf("Race synthetic attachment page with enough text.")
    msg = message()
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename="race.pdf")
    document_id = await _processed_mail(web, session_factory, as_bytes(msg))
    direct = web.post(
        UPLOAD, files={"file": ("race.pdf", pdf, "application/pdf")}, headers=_csrf(web)
    ).json()["id"]
    real = attachments_module._existing
    calls = 0

    async def miss_once(*args: Any) -> uuid.UUID | None:
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real(*args)

    monkeypatch.setattr(attachments_module, "_existing", miss_once)
    response = _import(web, document_id)
    assert response.json() == {"detail": "duplicate", "document_id": direct}


async def test_unexpected_integrity_error_is_raised(
    web: TestClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.pdfs import text_pdf

    pdf = text_pdf("Other synthetic attachment page with enough text.")
    msg = message()
    msg.add_attachment(pdf, maintype="application", subtype="pdf", filename="x.pdf")
    document_id = await _processed_mail(web, session_factory, as_bytes(msg))
    web.post(UPLOAD, files={"file": ("x.pdf", pdf, "application/pdf")}, headers=_csrf(web))

    async def never(*_: Any) -> None:
        return None

    monkeypatch.setattr(attachments_module, "_existing", never)
    with pytest.raises(Exception, match="uq_documents_owner_sha256"):
        _import(web, document_id)


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (
            b"From: a@example.org\r\nSubject: s\r\nMIME-Version: 1.0\r\n"
            b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
            + b"".join(b"--b\r\nContent-Type: text/plain\r\n\r\nx\r\n" for _ in range(250))
            + b"--b--\r\n",
            "email_too_complex",
        ),
    ],
)
async def test_hostile_mail_fails_cleanly(
    web: TestClient, session_factory: Factory, data: bytes, code: str
) -> None:
    await _signed_in(web, session_factory)
    document_id = _upload(web, data)
    await _drain()
    listed = web.get(f"{DOCS}/{document_id}").json()
    assert (listed["state"], listed["error_code"]) == ("FAILED", code)
