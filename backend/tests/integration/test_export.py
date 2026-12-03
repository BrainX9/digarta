"""Export to Paperless-ngx with task tracking and reconciliation (#29, ADR-0007).

Paperless-ngx is simulated by ``FakePaperless`` behind the real outbound client; the tests
against a real Paperless-ngx are in ``tests/paperless``.
"""

import hashlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.config import Settings, get_settings
from digarta.core.crypto import SecretBox, generate_key, read_key_file
from digarta.documents import export as export_module
from digarta.documents.models import DocumentExport
from digarta.ingestion.models import Document
from digarta.jobs.worker import run_workers
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.paperless import tasks
from digarta.paperless.connections import associated_data
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata
from digarta.paperless.upload import upload as paperless_upload
from digarta.storage.layout import StorageLayout
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_upload_api import UPLOAD, _client, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"
TOKEN = "e" * 40  # synthetic placeholder


@dataclass
class FakePaperless:
    """Keeps uploads and tasks like Paperless-ngx 3.x; ``mode`` changes the next answers."""

    upload_mode: str = "ok"  # ok, reject, timeout, refused, server_error
    task_mode: str = "success"  # success, pending, failure, duplicate, missing, error
    posts: list[httpx2.Request] = field(default_factory=list)
    documents: dict[int, str] = field(default_factory=dict)  # id -> sha256
    tasks: dict[str, str] = field(default_factory=dict)  # task id -> sha256

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.path
        if request.headers.get("authorization") != f"Token {TOKEN}":
            return httpx2.Response(401)
        if path.endswith("/post_document/"):
            return self._post(request)
        if path.endswith("/tasks/"):
            return self._task(request.url.params["task_id"])
        if path.endswith("/documents/"):
            wanted = request.url.params["checksum__iexact"]
            found = [{"id": i} for i, sha in self.documents.items() if sha == wanted]
            return httpx2.Response(200, content=json.dumps({"count": len(found), "results": found}))
        return httpx2.Response(404)

    def _post(self, request: httpx2.Request) -> httpx2.Response:
        self.posts.append(request)
        body = request.read()
        part = body.index(b'name="document"')
        start = body.index(b"\r\n\r\n", part) + 4
        sha = hashlib.sha256(body[start : body.index(b"\r\n--", start)]).hexdigest()
        match self.upload_mode:
            case "reject":
                return httpx2.Response(400, content=b'{"tags": ["Invalid pk"]}')
            case "refused":
                raise httpx2.ConnectError("refused")
            case "timeout":
                self._store(sha)  # it arrived, but the answer was lost
                raise httpx2.ReadTimeout("lost")
            case "server_error":
                return httpx2.Response(502)
        task_id = str(uuid.uuid4())
        self.tasks[task_id] = sha
        return httpx2.Response(200, content=json.dumps(task_id))

    def _store(self, sha: str) -> int:
        for paperless_id, known in self.documents.items():
            if known == sha:
                return paperless_id
        paperless_id = len(self.documents) + 100
        self.documents[paperless_id] = sha
        return paperless_id

    def _task(self, task_id: str) -> httpx2.Response:
        sha = self.tasks.get(task_id)
        if self.task_mode == "error":
            return httpx2.Response(500)
        if sha is None or self.task_mode == "missing":
            return httpx2.Response(200, content=b"[]")
        match self.task_mode:
            case "pending":
                task: dict[str, Any] = {"status": "started", "result_data": None}
            case "failure":
                task = {"status": "failure", "result_data": {"error": "x"}}
            case "success_without_id":
                self._store(sha)
                task = {"status": "success", "result_data": {}}
            case "duplicate":
                existing = self._store(sha)
                task = {"status": "failure", "result_data": {"duplicate_of": existing}}
            case _:
                task = {"status": "success", "result_data": {"document_id": self._store(sha)}}
        return httpx2.Response(200, content=json.dumps([{"task_id": task_id, **task}]))


async def _resolve(host: str, port: int) -> list[str]:
    return ["172.18.0.5"]


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))
        await connection.execute(text("DELETE FROM paperless_instances"))


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "digarta.key"
    path.write_text(generate_key())
    return path


@pytest.fixture
def box(key_file: Path) -> SecretBox:
    return read_key_file(key_file)


@pytest.fixture
def settings(database_url: str, key_file: Path) -> Settings:
    return Settings(
        database_url=database_url,
        secret_key_file=key_file,
        outbound_allowed_private=("paperless",),
    )


@pytest.fixture
def clock() -> Clock:
    return Clock(datetime.now(UTC))  # the worker uses the wall clock


@pytest.fixture
def web(settings: Settings, clock: Clock) -> Iterator[TestClient]:
    with _client(settings, clock) as client:
        yield client


@pytest.fixture
def paperless() -> FakePaperless:
    return FakePaperless()


def _outbound(paperless: FakePaperless) -> OutboundClient:
    return OutboundClient(
        allowlist=Allowlist.parse(["paperless"]),
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(paperless),
    )


@pytest.fixture
def runner(
    session_factory: Factory, box: SecretBox, paperless: FakePaperless, data_dir: Path
) -> export_module.ExportRunner:
    return export_module.ExportRunner(
        factory=session_factory,
        box=box,
        client=_outbound(paperless),
        layout=StorageLayout(data_dir),
    )


async def _approved(web: TestClient, factory: Factory, engine: AsyncEngine, box: SecretBox) -> str:
    """An approved document of a signed-in user with a connection and a filled cache."""
    user = await _signed_in(web, factory)
    document_id: str = web.post(
        UPLOAD,
        files={"file": ("rechnung.pdf", synthetic_pdf(), "application/pdf")},
        headers=_csrf(web),
    ).json()["id"]
    async with engine.begin() as raw:
        await raw.execute(text("DELETE FROM procrastinate_jobs"))
    async with factory() as db:
        instance = PaperlessInstance(
            id=uuid.uuid7(), name=f"Home {uuid.uuid4().hex[:6]}", base_url="http://paperless:8000"
        )
        db.add(instance)
        await db.flush()
        connection = PaperlessConnection(
            id=uuid.uuid7(),
            user_id=user.id,
            instance_id=instance.id,
            token_ciphertext=box.encrypt(TOKEN, associated_data(user.id, instance.id)),
            key_id=box.key_id,
            metadata_refreshed_at=datetime.now(UTC),
        )
        db.add(connection)
        await db.flush()
        db.add(
            PaperlessMetadata(
                connection_id=connection.id, kind="tag", paperless_id=3, name="Steuer", details={}
            )
        )
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="READY_FOR_ANALYSIS")
        )
        await db.commit()
        instance_id = instance.id
    content = {"instance_id": str(instance_id), "title": "Rechnung", "tags": [3]}
    saved = web.post(
        f"{DOCS}/{document_id}/revisions",
        json={"base_revision": 0, "content": content},
        headers=_csrf(web),
    )
    assert saved.status_code == 201, saved.text
    approved = web.post(f"{DOCS}/{document_id}/approval", json={"revision": 1}, headers=_csrf(web))
    assert approved.json()["state"] == "APPROVED"
    return document_id


def _export(web: TestClient, document_id: str) -> Any:
    return web.post(f"{DOCS}/{document_id}/export", headers=_csrf(web))


async def _state(
    factory: Factory, document_id: str
) -> tuple[str, str | None, int | None, str | None]:
    async with factory() as db:
        document = await db.get_one(Document, uuid.UUID(document_id))
        return (
            document.state,
            document.error_code,
            document.paperless_document_id,
            document.export_result,
        )


async def _exports(factory: Factory, document_id: str) -> list[DocumentExport]:
    async with factory() as db:
        return list(
            await db.scalars(
                select(DocumentExport)
                .where(DocumentExport.document_id == uuid.UUID(document_id))
                .order_by(DocumentExport.started_at)
            )
        )


async def _run_until_done(
    runner: export_module.ExportRunner, document_id: str, steps: int = 10
) -> int | None:
    delay: int | None = 0
    for _ in range(steps):
        delay = await runner.run(uuid.UUID(document_id))
        if delay is None:
            return None
    return delay


async def test_happy_path(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    started = _export(web, document_id)
    assert (started.status_code, started.json()["state"]) == (202, "EXPORTING")
    assert await runner.run(uuid.UUID(document_id)) == 10
    assert (await _state(session_factory, document_id))[0] == "EXPORT_VERIFYING"
    assert await runner.run(uuid.UUID(document_id)) is None
    assert await _state(session_factory, document_id) == ("COMPLETED", None, 100, "created")
    assert len(paperless.posts) == 1
    body = paperless.posts[0].read()
    assert b'name="title"\r\n\r\nRechnung' in body
    assert b'name="tags"\r\n\r\n3' in body
    (attempt,) = await _exports(session_factory, document_id)
    assert (attempt.status, attempt.result, attempt.paperless_document_id) == (
        "completed",
        "created",
        100,
    )
    info = web.get(f"{DOCS}/{document_id}").json()
    assert (info["paperless_document_id"], info["export_result"]) == (100, "created")
    async with session_factory() as db:
        actions = [
            e.action
            for e in await db.scalars(
                select(AuditEvent)
                .where(AuditEvent.object_id == document_id)
                .order_by(AuditEvent.id)
            )
        ]
    assert actions[-2:] == ["document.export", "document.export.complete"]
    assert await runner.run(uuid.UUID(document_id)) is None  # nothing left to do


async def test_duplicate_is_completed_as_already_present(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    paperless.task_mode = "duplicate"
    await _run_until_done(runner, document_id)
    assert await _state(session_factory, document_id) == ("COMPLETED", None, 100, "already_present")


async def test_interruption_after_upload_never_uploads_twice(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    real_upload = paperless_upload

    async def upload_then_crash(*args: Any, **kwargs: Any) -> str:
        task = await real_upload(*args, **kwargs)
        paperless.task_mode = "success"
        paperless._task(task)  # Paperless-ngx consumed it
        raise SystemExit("worker killed")

    monkeypatch.setattr(export_module, "upload", upload_then_crash)
    with pytest.raises(SystemExit):
        await runner.run(uuid.UUID(document_id))
    monkeypatch.setattr(export_module, "upload", real_upload)
    (attempt,) = await _exports(session_factory, document_id)
    assert attempt.status == "uploading"  # recorded before the upload

    assert await _run_until_done(runner, document_id) is None
    assert await _state(session_factory, document_id) == (
        "COMPLETED",
        None,
        100,
        "found_by_checksum",
    )
    assert len(paperless.posts) == 1


@pytest.mark.parametrize(
    ("mode", "code"), [("reject", "paperless_rejected"), ("refused", "paperless_unavailable")]
)
async def test_definite_failures(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
    mode: str,
    code: str,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    paperless.upload_mode = mode
    assert await runner.run(uuid.UUID(document_id)) is None
    assert await _state(session_factory, document_id) == ("FAILED", code, None, None)
    info = web.get(f"{DOCS}/{document_id}").json()
    assert (info["failed_stage"], info["retryable"]) == ("export", True)

    # A retry reconciles first: proven absent -> APPROVED, then a new upload is possible.
    retried = web.post(f"{DOCS}/{document_id}/retry", headers=_csrf(web))
    assert retried.json()["state"] == "RECONCILING"
    paperless.upload_mode = "ok"
    await _run_until_done(runner, document_id)
    assert (await _state(session_factory, document_id))[0] == "APPROVED"
    _export(web, document_id)
    await _run_until_done(runner, document_id)
    assert (await _state(session_factory, document_id))[0] == "COMPLETED"
    assert len(paperless.posts) == 2  # the failed attempt and the new upload


async def test_lost_answer_is_found_by_checksum(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    paperless.upload_mode = "timeout"
    assert await runner.run(uuid.UUID(document_id)) == 10
    assert (await _state(session_factory, document_id))[0] == "RECONCILING"
    assert await runner.run(uuid.UUID(document_id)) is None
    assert await _state(session_factory, document_id) == (
        "COMPLETED",
        None,
        100,
        "found_by_checksum",
    )
    assert len(paperless.posts) == 1


async def test_unclear_upload_waits_before_it_counts_as_absent(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    paperless.upload_mode = "server_error"
    await runner.run(uuid.UUID(document_id))
    assert await runner.run(uuid.UUID(document_id)) == 10  # not found yet: wait
    assert (await _state(session_factory, document_id))[0] == "RECONCILING"
    later = datetime.now(UTC) + timedelta(minutes=16)
    runner.now = lambda: later
    assert await runner.run(uuid.UUID(document_id)) is None
    assert (await _state(session_factory, document_id))[0] == "APPROVED"
    (attempt,) = await _exports(session_factory, document_id)
    assert (attempt.status, attempt.error_code) == ("failed", "invalid_response")


async def test_task_tracking(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    await runner.run(uuid.UUID(document_id))
    base = datetime.now(UTC)
    paperless.task_mode = "pending"
    for minutes, delay in [(1, 10), (5, 30), (30, 120), (120, 600)]:
        runner.now = lambda m=minutes: base + timedelta(minutes=m)  # type: ignore[misc]
        assert await runner.run(uuid.UUID(document_id)) == delay
    paperless.task_mode = "error"  # Paperless-ngx temporarily unreachable
    assert await runner.run(uuid.UUID(document_id)) == 600
    runner.now = lambda: base + timedelta(hours=25)
    assert await runner.run(uuid.UUID(document_id)) is None
    assert await _state(session_factory, document_id) == ("FAILED", "export_stalled", None, None)


async def test_missing_task_is_reconciled(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    await runner.run(uuid.UUID(document_id))
    paperless.task_mode = "missing"
    assert await runner.run(uuid.UUID(document_id)) == 10
    runner.now = lambda: datetime.now(UTC) + timedelta(minutes=16)
    assert await runner.run(uuid.UUID(document_id)) == 0
    assert (await _state(session_factory, document_id))[0] == "RECONCILING"
    assert await runner.run(uuid.UUID(document_id)) is None
    assert (await _state(session_factory, document_id))[0] == "APPROVED"  # never consumed


@pytest.mark.parametrize(
    ("task_mode", "expected"),
    [
        ("pending", "EXPORT_VERIFYING"),
        ("success", "COMPLETED"),
        ("failure", "APPROVED"),
        ("duplicate", "COMPLETED"),
    ],
)
async def test_reconciling_with_a_known_task(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
    task_mode: str,
    expected: str,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    await runner.run(uuid.UUID(document_id))
    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="RECONCILING")
        )
        await db.commit()
    paperless.task_mode = task_mode
    await runner.run(uuid.UUID(document_id))
    assert (await _state(session_factory, document_id))[0] == expected


async def test_consumption_failure(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    await runner.run(uuid.UUID(document_id))
    paperless.task_mode = "failure"
    assert await runner.run(uuid.UUID(document_id)) is None
    assert await _state(session_factory, document_id) == (
        "FAILED",
        "paperless_consumption_failed",
        None,
        None,
    )


async def test_reconciliation_errors(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: FakePaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    paperless.upload_mode = "server_error"
    await runner.run(uuid.UUID(document_id))
    paperless.task_mode = "error"
    async with session_factory() as db:
        await db.execute(
            update(DocumentExport).values(task_id="0f3b1c2d-1111-4222-8333-444455556666")
        )
        await db.commit()
    paperless.tasks["0f3b1c2d-1111-4222-8333-444455556666"] = "x"
    assert await runner.run(uuid.UUID(document_id)) == 10
    runner.now = lambda: datetime.now(UTC) + timedelta(hours=25)
    assert await runner.run(uuid.UUID(document_id)) is None
    assert await _state(session_factory, document_id) == ("FAILED", "export_stalled", None, None)


async def test_retry_without_any_attempt_returns_to_approved(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    data_dir: Path,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    async with session_factory() as db:
        await db.execute(text("DELETE FROM paperless_connections"))
        await db.commit()
    await runner.run(uuid.UUID(document_id))
    assert await _state(session_factory, document_id) == ("FAILED", "not_connected", None, None)
    web.post(f"{DOCS}/{document_id}/retry", headers=_csrf(web))
    await runner.run(uuid.UUID(document_id))
    assert (await _state(session_factory, document_id))[0] == "APPROVED"


async def test_changed_file_and_unreadable_token(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    data_dir: Path,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    no_key = export_module.ExportRunner(
        factory=session_factory, box=None, client=runner.client, layout=runner.layout
    )
    await no_key.run(uuid.UUID(document_id))
    assert await _state(session_factory, document_id) == ("FAILED", "token_unreadable", None, None)

    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="EXPORTING", failed_stage=None, error_code=None)
        )
        await db.execute(update(PaperlessConnection).values(key_id="00000000"))
        await db.commit()
    await runner.run(uuid.UUID(document_id))
    assert await _state(session_factory, document_id) == ("FAILED", "token_unreadable", None, None)

    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="EXPORTING", failed_stage=None, error_code=None)
        )
        await db.commit()
    original = data_dir / "originals" / uuid.UUID(document_id).hex[-2:] / f"{document_id}.pdf"
    original.chmod(0o640)
    original.write_bytes(b"%PDF-1.7 changed")
    await runner.run(uuid.UUID(document_id))
    assert await _state(session_factory, document_id) == ("FAILED", "original_modified", None, None)


async def test_start_conditions(
    web: TestClient,
    settings: Settings,
    clock: Clock,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    assert web.post(f"{DOCS}/{document_id}/export").status_code == 403  # CSRF
    key = _create(web)["key"]
    assert (
        web.post(
            f"{DOCS}/{document_id}/export", headers={"Authorization": f"Bearer {key}"}
        ).status_code
        == 401
    )
    assert _export(web, str(uuid.uuid4())).status_code == 404
    async with session_factory() as db:
        await db.execute(text("DELETE FROM paperless_connections"))
        await db.commit()
    assert _export(web, document_id).json()["detail"] == "not_connected"
    web.delete(f"{DOCS}/{document_id}/approval", headers=_csrf(web))
    assert _export(web, document_id).json()["detail"] == "wrong_state"
    no_key = Settings(database_url=settings.database_url)
    with _client(no_key, clock) as other:
        await _signed_in(other, session_factory)
        assert _export(other, document_id).status_code == 503


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
async def test_other_users_cannot_export(
    web: TestClient,
    settings: Settings,
    clock: Clock,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    role: Role,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    with _client(settings, clock) as other:
        await _signed_in(other, session_factory, role=role)
        assert _export(other, document_id).status_code == 404
    assert (await _state(session_factory, document_id))[0] == "APPROVED"


async def test_concurrent_start_is_a_conflict(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.orm.exc import StaleDataError

    document_id = await _approved(web, session_factory, engine, box)

    async def stale(*_: Any, **__: Any) -> None:
        raise StaleDataError("changed")

    monkeypatch.setattr(export_module, "record_event", stale)
    assert _export(web, document_id).json()["detail"] == "conflict"


async def test_worker_runs_the_steps_and_the_reconciler_requeues(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    paperless: FakePaperless,
    data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tasks, "outbound_client", lambda _s: _outbound(paperless))
    monkeypatch.setattr(tasks, "secret_box", lambda _s: box)
    monkeypatch.setattr(tasks, "storage_layout", lambda _s: StorageLayout(data_dir))
    scheduled: list[int] = []
    real_schedule = tasks.schedule_export

    async def schedule_now(document_id: str, delay: int) -> None:
        scheduled.append(delay)
        await real_schedule(document_id, 0)

    monkeypatch.setattr(tasks, "schedule_export", schedule_now)
    document_id = await _approved(web, session_factory, engine, box)
    _export(web, document_id)
    await run_workers(get_settings(), wait=False)
    assert await _state(session_factory, document_id) == ("COMPLETED", None, 100, "created")
    assert scheduled == [10]

    # A document left in an export state without a job is picked up again.
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
    async with session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="RECONCILING")
        )
        await db.commit()
    assert await export_module.requeue_lost(session_factory) == 1
    assert await export_module.requeue_lost(session_factory) == 0
    await run_workers(get_settings(), wait=False)
    assert (await _state(session_factory, document_id))[0] == "COMPLETED"


def test_production_helpers(settings: Settings) -> None:
    assert tasks.storage_layout(settings).root == settings.data_dir
    assert export_module.poll_delay(timedelta(hours=3)) == 600


def test_e_mails_export_their_body_pdf(data_dir: Path) -> None:
    layout = StorageLayout(data_dir)
    document = Document(id=uuid.uuid7(), kind="eml")
    assert export_module.export_file(layout, document).name == "body.pdf"


async def test_job_runs_immediate_steps_in_one_go(monkeypatch: pytest.MonkeyPatch) -> None:
    from typing import cast

    from procrastinate.job_context import JobContext

    delays = iter([0, 0, 30])
    scheduled: list[int] = []

    class Runner:
        def __init__(self, **_: Any) -> None:
            pass

        async def run(self, _: uuid.UUID) -> int | None:
            return next(delays)

    async def remember(_: str, delay: int) -> None:
        scheduled.append(delay)

    monkeypatch.setattr(export_module, "ExportRunner", Runner)
    monkeypatch.setattr(tasks, "schedule_export", remember)
    context = cast(JobContext, type("C", (), {"additional_context": {"session_factory": None}})())
    await tasks.export_document.func(context, document_id=str(uuid.uuid4()))
    assert scheduled == [30]


async def test_verifying_without_an_attempt_is_reconciled(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    async with session_factory() as db:  # inconsistent data must not upload anything
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(document_id))
            .values(state="EXPORT_VERIFYING")
        )
        await db.commit()
    assert await runner.run(uuid.UUID(document_id)) == 0
    assert (await _state(session_factory, document_id))[0] == "RECONCILING"
    assert await runner.run(uuid.UUID(document_id)) is None
    assert (await _state(session_factory, document_id))[0] == "APPROVED"


@pytest.mark.parametrize(
    ("original", "expected"),
    [
        ("Rechnung März.pdf", "Rechnung März.pdf"),
        ("mail.eml", "mail.pdf"),
        ('../evil"\x00name.pdf', 'evil"name.pdf'),
        ("..", None),
        (None, None),
    ],
)
def test_upload_filename(original: str | None, expected: str | None) -> None:
    document = Document(
        id=uuid.UUID("01a23900-0000-7000-8000-000000000042"), original_filename=original
    )
    assert export_module.upload_filename(document) == (expected or f"{document.id}.pdf")
