"""Upload endpoint end to end against PostgreSQL with synthetic files (#14, FR-11, FR-13)."""

import hashlib
import os
import stat
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fpdf import FPDF
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings
from digarta.core.deps import get_now
from digarta.ingestion import upload as upload_module
from digarta.ingestion.models import Document
from digarta.main import create_app
from digarta.users.models import User
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf, _user

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
UPLOAD = "/api/v1/documents/upload"
MIB = 1024 * 1024


def synthetic_pdf(tag: str = "") -> bytes:
    """A small, unique, valid PDF with a text layer (processed without OCR)."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.multi_cell(0, 8, f"Synthetic test document {tag} {uuid.uuid4()}")
    return bytes(pdf.output())


EML = (
    b"From: Alice Example <alice@example.org>\r\nTo: bob@example.org\r\n"
    b"Subject: Synthetic invoice\r\nDate: Wed, 02 Dec 2026 09:00:00 +0100\r\n\r\nHello.\r\n"
)


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime(2026, 12, 2, 10, 0, tzinfo=UTC))


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url)


def _client(settings: Settings, clock: Clock) -> TestClient:
    app = create_app(settings)
    app.dependency_overrides[get_now] = lambda: clock.now
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def web(settings: Settings, clock: Clock) -> Iterator[TestClient]:
    with _client(settings, clock) as client:
        yield client


@pytest.fixture
def bare(settings: Settings, clock: Clock) -> Iterator[TestClient]:
    with _client(settings, clock) as client:
        yield client


async def _key(web: TestClient, factory: Factory) -> tuple[User, dict[str, str]]:
    user = await _signed_in(web, factory)
    return user, {"Authorization": f"Bearer {_create(web)['key']}"}


def _post(
    client: TestClient,
    content: bytes,
    headers: dict[str, str],
    filename: str = "scan.pdf",
    content_type: str = "application/pdf",
) -> Any:
    return client.post(UPLOAD, files={"file": (filename, content, content_type)}, headers=headers)


def _stored_files(data_dir: Path) -> list[Path]:
    return [p for p in (data_dir / "originals").rglob("*") if p.is_file()]


def _assert_clean(data_dir: Path, expected: int = 0) -> None:
    assert len(_stored_files(data_dir)) == expected
    assert os.listdir(data_dir / "tmp") == []


async def _events(factory: Factory, user: User) -> list[AuditEvent]:
    async with factory() as db:
        return list(
            await db.scalars(
                select(AuditEvent)
                .where(AuditEvent.actor_user_id == user.id, AuditEvent.action == "document.upload")
                .order_by(AuditEvent.id)
            )
        )


async def test_upload_with_api_key(
    web: TestClient, bare: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    user, headers = await _key(web, session_factory)
    content = synthetic_pdf()
    response = _post(
        bare, content, headers, filename="Rechnung März.pdf", content_type="text/plain"
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["state"] == "OCR_PENDING"
    assert body["kind"] == "pdf"
    assert body["filename"] == "Rechnung März.pdf"
    assert body["size_bytes"] == len(content)
    assert body["sha256"] == hashlib.sha256(content).hexdigest()

    document_id = uuid.UUID(body["id"])
    path = data_dir / "originals" / document_id.hex[-2:] / f"{document_id}.pdf"
    assert path.read_bytes() == content
    assert stat.S_IMODE(path.stat().st_mode) == 0o440
    _assert_clean(data_dir, expected=1)

    async with session_factory() as db:
        document = await db.get_one(Document, document_id)
    assert document.owner_id == user.id
    assert document.source == "api"
    assert document.state == "OCR_PENDING"

    [event] = await _events(session_factory, user)
    assert event.outcome == "success"
    assert event.object_id == str(document_id)
    assert event.details == {
        "file_kind": "pdf",
        "size_bytes": len(content),
        "auth_method": "api_key",
    }
    assert "März" not in str(event.details)


async def test_upload_with_session_requires_csrf(
    web: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    await _signed_in(web, session_factory)
    content = synthetic_pdf()
    assert _post(web, content, {}).status_code == 403
    response = _post(web, content, _csrf(web))
    assert response.status_code == 201
    async with session_factory() as db:
        document = await db.get_one(Document, uuid.UUID(response.json()["id"]))
    assert document.source == "web"


def test_upload_requires_authentication(bare: TestClient, data_dir: Path) -> None:
    response = _post(bare, synthetic_pdf(), {})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    _assert_clean(data_dir)


async def test_email_upload(web: TestClient, bare: TestClient, session_factory: Factory) -> None:
    _, headers = await _key(web, session_factory)
    response = _post(bare, EML, headers, filename="mail.eml", content_type="message/rfc822")
    assert response.status_code == 201
    assert response.json()["kind"] == "eml"


async def test_duplicate_is_reported_per_user(
    settings: Settings,
    clock: Clock,
    web: TestClient,
    bare: TestClient,
    session_factory: Factory,
    data_dir: Path,
) -> None:
    user, headers = await _key(web, session_factory)
    content = synthetic_pdf()
    first = _post(bare, content, headers).json()["id"]
    response = _post(bare, content, headers, filename="again.pdf")
    # 0.8.0 (ADR-0022): a repeated delivery is a success with the existing document.
    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["duplicate"], body["filename"]) == (first, True, "scan.pdf")
    assert response.headers["location"] == f"/api/v1/documents/{first}"
    _assert_clean(data_dir, expected=1)
    failures = [e for e in await _events(session_factory, user) if e.outcome == "failure"]
    assert [e.details["reason"] for e in failures] == ["duplicate"]
    assert failures[0].object_id == first

    with _client(settings, clock) as other_web, _client(settings, clock) as other_bare:
        _, other_headers = await _key(other_web, session_factory)
        assert _post(other_bare, content, other_headers).status_code == 201  # no cross-user leak
    _assert_clean(data_dir, expected=2)


@pytest.mark.parametrize(
    ("content", "filename"),
    [
        (b"", "empty.pdf"),
        (b"<!DOCTYPE html><script>alert(1)</script>", "invoice.pdf"),
        (b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>', "scan.pdf"),
        (b"#!/bin/sh\necho pwned\n", "run.pdf"),
        (b"PK\x03\x04" + b"\x00" * 2048 + b"%PDF-1.7", "polyglot.pdf"),
        (b"\x00\x01\x02 binary noise" * 100, "noise.eml"),
    ],
)
async def test_unsupported_types_are_rejected(
    web: TestClient,
    bare: TestClient,
    session_factory: Factory,
    data_dir: Path,
    content: bytes,
    filename: str,
) -> None:
    user, headers = await _key(web, session_factory)
    response = _post(bare, content, headers, filename=filename)
    assert response.status_code == 415
    _assert_clean(data_dir)
    [event] = await _events(session_factory, user)
    assert event.details == {"reason": "unsupported_type", "auth_method": "api_key"}


@pytest.mark.parametrize(
    "request_kwargs",
    [
        {"json": {"file": "not multipart"}},
        {"content": b"--x\r\n", "headers": {"Content-Type": "multipart/form-data; boundary=x"}},
        {"files": {"document": ("a.pdf", b"%PDF-1.7", "application/pdf")}},
        {"data": {"file": "%PDF-1.7 as a plain field"}, "files": {"x": ("", b"", "a/b")}},
        {
            "files": [
                ("file", ("a.pdf", b"%PDF-1.7 one", "application/pdf")),
                ("file", ("b.pdf", b"%PDF-1.7 two", "application/pdf")),
            ]
        },
    ],
)
async def test_malformed_requests_are_rejected(
    web: TestClient,
    bare: TestClient,
    session_factory: Factory,
    data_dir: Path,
    request_kwargs: dict[str, Any],
) -> None:
    _, headers = await _key(web, session_factory)
    extra_headers = request_kwargs.pop("headers", {})
    response = bare.post(UPLOAD, headers={**headers, **extra_headers}, **request_kwargs)
    assert response.status_code == 400
    _assert_clean(data_dir)


async def test_size_limit_by_content_length_and_while_streaming(
    database_url: str, clock: Clock, session_factory: Factory, data_dir: Path
) -> None:
    limited = Settings(database_url=database_url, upload_max_mb=1)
    with _client(limited, clock) as web, _client(limited, clock) as bare:
        user, headers = await _key(web, session_factory)
        exact = b"%PDF-1.7\n" + b"0" * (MIB - 9)
        assert _post(bare, exact, headers).status_code == 201

        too_big = b"%PDF-1.7\n" + b"1" * (MIB + 128 * 1024)
        assert _post(bare, too_big, headers).status_code == 413  # Content-Length check

        slightly = b"%PDF-1.7\n" + b"2" * MIB  # within the multipart allowance
        assert _post(bare, slightly, headers).status_code == 413  # streaming check

        boundary = "streamBoundary"
        chunked = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.pdf"'
                f"\r\n\r\n"
            ).encode()
            + too_big
            + f"\r\n--{boundary}--\r\n".encode()
        )

        def stream() -> Iterator[bytes]:  # no Content-Length: chunked transfer
            for i in range(0, len(chunked), 64 * 1024):
                yield chunked[i : i + 64 * 1024]

        response = bare.post(
            UPLOAD,
            content=stream(),
            headers={**headers, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        assert response.status_code == 413
    _assert_clean(data_dir, expected=1)
    reasons = [e.details.get("reason") for e in await _events(session_factory, user)]
    assert reasons == [None, "too_large", "too_large", "too_large"]


async def test_rate_limit_counts_every_attempt(
    database_url: str, clock: Clock, session_factory: Factory, data_dir: Path
) -> None:
    limited = Settings(database_url=database_url, upload_rate_limit=2)
    with _client(limited, clock) as web, _client(limited, clock) as bare:
        user, headers = await _key(web, session_factory)
        assert _post(bare, b"not a pdf", headers).status_code == 415  # rejected, still counted
        assert _post(bare, synthetic_pdf(), headers).status_code == 201
        response = _post(bare, synthetic_pdf(), headers)
        assert response.status_code == 429
        assert response.headers["retry-after"] == "600"
        clock.advance(minutes=4)
        assert _post(bare, synthetic_pdf(), headers).headers["retry-after"] == "360"
        clock.advance(minutes=6)
        assert _post(bare, synthetic_pdf(), headers).status_code == 201  # new window
    _assert_clean(data_dir, expected=2)
    outcomes = [e.outcome for e in await _events(session_factory, user)]
    assert outcomes == ["failure", "success", "success"]  # throttled attempts are not audited


async def test_insufficient_storage(
    database_url: str, clock: Clock, session_factory: Factory, data_dir: Path
) -> None:
    usage = os.statvfs(data_dir)
    free_mb = usage.f_bavail * usage.f_frsize // MIB
    full = Settings(database_url=database_url, storage_min_free_mb=min(free_mb + 1024, 1024 * 1024))
    with _client(full, clock) as web, _client(full, clock) as bare:
        _, headers = await _key(web, session_factory)
        assert _post(bare, synthetic_pdf(), headers).status_code == 507
    _assert_clean(data_dir)


async def test_hostile_filename_is_display_only(
    web: TestClient, bare: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    _, headers = await _key(web, session_factory)
    response = _post(bare, synthetic_pdf(), headers, filename="../../etc/passwd‮.pdf")
    assert response.status_code == 201
    assert response.json()["filename"] == "passwd.pdf"
    [stored] = _stored_files(data_dir)
    assert stored.name == f"{response.json()['id']}.pdf"
    assert not (data_dir.parent / "etc").exists()


async def test_concurrent_duplicate_is_caught_by_the_unique_index(
    web: TestClient,
    bare: TestClient,
    session_factory: Factory,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers = await _key(web, session_factory)
    content = synthetic_pdf()
    first = _post(bare, content, headers).json()["id"]
    real = upload_module._existing
    calls = 0

    async def miss_once(*args: Any) -> uuid.UUID | None:
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real(*args)  # simulate the race window

    monkeypatch.setattr(upload_module, "_existing", miss_once)
    response = _post(bare, content, headers)
    assert response.status_code == 200
    assert (response.json()["id"], response.json()["duplicate"]) == (first, True)
    _assert_clean(data_dir, expected=1)


async def test_unexpected_database_error_removes_the_file(
    web: TestClient,
    bare: TestClient,
    session_factory: Factory,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, headers = await _key(web, session_factory)
    content = synthetic_pdf()
    assert _post(bare, content, headers).status_code == 201

    async def never(*_: Any) -> None:
        return None

    monkeypatch.setattr(upload_module, "_existing", never)
    with pytest.raises(Exception, match="uq_documents_owner_sha256"):
        _post(bare, content, headers)
    _assert_clean(data_dir, expected=1)


async def test_owner_cannot_be_deleted_while_documents_exist(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    user, headers = await _key(web, session_factory)
    assert _post(bare, synthetic_pdf(), headers).status_code == 201
    async with session_factory() as db:
        await db.delete(await db.get_one(User, user.id))
        with pytest.raises(Exception, match="fk_documents_owner_id_users"):
            await db.commit()


async def test_upload_throttle_rows_are_purged(session_factory: Factory) -> None:
    from digarta.ingestion.models import UploadThrottle
    from digarta.ingestion.throttle import purge_stale_upload_throttles

    user = await _user(session_factory)
    now = datetime.now(UTC)
    async with session_factory() as db:
        db.add(
            UploadThrottle(
                user_id=user.id, window_started_at=datetime(2020, 1, 1, tzinfo=UTC), attempts=3
            )
        )
        await db.commit()
        removed = await purge_stale_upload_throttles(
            db, now=now, settings=Settings(database_url="postgresql+psycopg://x@localhost/x")
        )
        await db.commit()
    assert removed >= 1


# --- 0.8.0: delivery confirmation (ADR-0022) ------------------------------------------------


async def _jobs(factory: Factory) -> int:
    from sqlalchemy import text

    async with factory() as db:
        return int(await db.scalar(text("SELECT count(*) FROM procrastinate_jobs")) or 0)


async def _same(factory: Factory, content: bytes) -> int:
    digest = hashlib.sha256(content).hexdigest()
    async with factory() as db:
        return len(list(await db.scalars(select(Document).where(Document.sha256 == digest))))


async def test_a_new_upload_is_created_with_location_and_full_answer(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    _, headers = await _key(web, session_factory)
    response = _post(bare, synthetic_pdf("new"), headers)
    assert response.status_code == 201
    body = response.json()
    assert response.headers["location"] == f"/api/v1/documents/{body['id']}"
    assert body["duplicate"] is False
    assert body["privacy_class"] == 1
    assert body["document_url"] == f"https://testserver/documents/{body['id']}"
    assert set(body) == {
        "id",
        "duplicate",
        "state",
        "kind",
        "filename",
        "size_bytes",
        "sha256",
        "privacy_class",
        "created_at",
        "document_url",
    }


async def test_a_repeated_delivery_starts_nothing_new(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    _, headers = await _key(web, session_factory)
    second_key = {"Authorization": f"Bearer {_create(web)['key']}"}
    content = synthetic_pdf("again")
    first = _post(bare, content, headers).json()
    jobs = await _jobs(session_factory)
    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(first["id"]))
            .values(privacy_class=2)  # changed after the upload
        )
        await db.commit()
    for key in (headers, second_key):  # another key of the same user: the same document
        again = _post(bare, content, key)
        assert again.status_code == 200
        assert (again.json()["id"], again.json()["duplicate"]) == (first["id"], True)
        assert again.json()["privacy_class"] == 2  # the existing document's class, unchanged
    assert await _jobs(session_factory) == jobs  # no second processing job
    assert await _same(session_factory, content) == 1


async def test_parallel_deliveries_create_one_document(
    web: TestClient, settings: Settings, clock: Clock, session_factory: Factory
) -> None:
    import concurrent.futures

    _, headers = await _key(web, session_factory)
    content = synthetic_pdf("parallel")
    clients = [_client(settings, clock) for _ in range(4)]
    try:
        for client in clients:
            client.__enter__()
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            codes = sorted(
                r.status_code for r in pool.map(lambda c: _post(c, content, headers), clients)
            )
    finally:
        for client in clients:
            client.__exit__(None, None, None)
    assert codes.count(201) == 1
    assert set(codes) <= {200, 201}
    assert await _same(session_factory, content) == 1


async def test_a_purged_document_is_no_duplicate(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    _, headers = await _key(web, session_factory)
    content = synthetic_pdf("purged")
    first = _post(bare, content, headers).json()["id"]
    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(first))
            .values(purged_at=datetime.now(UTC), original_filename=None)
        )
        await db.commit()
    again = _post(bare, content, headers)
    assert again.status_code == 201
    assert again.json()["id"] != first
    assert again.json()["duplicate"] is False


async def test_errors_keep_their_codes(
    web: TestClient, bare: TestClient, session_factory: Factory
) -> None:
    _, headers = await _key(web, session_factory)
    assert _post(bare, b"not a pdf", headers).status_code == 415
    assert bare.post(UPLOAD, content=b"x", headers=headers).status_code == 400
    assert _post(bare, synthetic_pdf(), {"Authorization": "Bearer dgk_wrong"}).status_code == 401
