"""Automatic processing by automation rules (0.7.0 sprint 2b, ADR-0019) against PostgreSQL:
suggestion, automatic approval and automatic export as separate steps (variants A-D), privacy
classes before every AI call, the permission at execution, idempotency and failures. The AI is
the recording ``FakeProvider``; nothing leaves the test."""

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.ai import admin
from digarta.ai.models import AIModel
from digarta.ai.provider import AIError, AIErrorCode, FakeProvider
from digarta.core.config import Settings, get_settings
from digarta.documents.models import DocumentRevision
from digarta.ingestion.models import Document
from digarta.jobs.worker import run_workers
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.processing.models import DocumentText
from digarta.rules import runner
from digarta.rules.models import AutomationRun
from digarta.storage.layout import StorageLayout
from digarta.users.models import User
from tests.integration.test_api_keys_api import _create, _signed_in
from tests.integration.test_auth_api import Clock, _csrf
from tests.integration.test_revisions_api import _cache
from tests.integration.test_suggestions import _model, _run
from tests.integration.test_upload_api import UPLOAD, _client, synthetic_pdf

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
RULES = "/api/v1/rules/automations"
DOCS = "/api/v1/documents"
TEXT = "From: Stadtwerke <rechnung@stadtwerke.example>\nStromrechnung November, Betrag 12,50 EUR"
GOOD = {"title": "Strom November", "correspondent": 1, "document_type": 2, "tags": [3]}


@pytest.fixture(autouse=True)
async def _clean(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_jobs"))
        await connection.execute(text("DELETE FROM upload_throttle"))
        await connection.execute(text("DELETE FROM paperless_instances"))
        await connection.execute(text("DELETE FROM ai_providers"))
        await connection.execute(
            text(
                "UPDATE system_settings SET default_document_class = 1, external_ai_enabled = true"
            )
        )


@pytest.fixture
def settings(database_url: str) -> Settings:
    return Settings(database_url=database_url, upload_rate_limit=50)


@pytest.fixture
def web(settings: Settings) -> Iterator[TestClient]:
    with _client(settings, Clock(datetime.now(UTC))) as client:
        yield client


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(admin, "provider_for", lambda *_: provider)
    return provider


class Setup:
    def __init__(
        self, user: User, instance_id: uuid.UUID, model_id: uuid.UUID, key: dict[str, Any]
    ) -> None:
        self.user, self.instance_id, self.model_id, self.key = user, instance_id, model_id, key

    @property
    def bearer(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key['key']}"}


async def _setup(web: TestClient, factory: Factory) -> Setup:
    user = await _signed_in(web, factory)
    async with factory() as db:
        await db.execute(update(User).where(User.id == user.id).values(automation_allowed=True))
        await db.commit()
    instance_id = await _cache(factory, user.id)
    model_id = await _model(factory)
    return Setup(user, instance_id, model_id, _create(web, "Scanner"))


def _rule(web: TestClient, setup: Setup, **actions: Any) -> dict[str, Any]:
    response = web.post(
        RULES,
        json={
            "name": "Scanner",
            "conditions": [{"kind": "api_key", "id": setup.key["id"]}],
            "actions": {"instance_id": str(setup.instance_id), **actions},
        },
        headers=_csrf(web),
    )
    assert response.status_code == 201, response.text
    rule: dict[str, Any] = response.json()
    return rule


def _ai(setup: Setup) -> dict[str, Any]:
    return {"mode": "ai", "model_id": str(setup.model_id)}


async def _uploaded(web: TestClient, factory: Factory, setup: Setup, page: str = TEXT) -> uuid.UUID:
    """Upload with the scanner key, then simulate text recognition (as the OCR job does)."""
    response = web.post(
        UPLOAD,
        files={"file": ("scan.pdf", synthetic_pdf(), "application/pdf")},
        headers=setup.bearer,
    )
    assert response.status_code == 201, response.text
    document_id = uuid.UUID(response.json()["id"])
    async with factory() as db:
        await db.execute(
            text("DELETE FROM procrastinate_jobs WHERE task_name = 'process_document'")
        )
        document = await db.get_one(Document, document_id)
        document.state = "READY_FOR_ANALYSIS"
        db.add(
            DocumentText(
                document_id=document_id, page=1, source="native", text=page, extraction_version="t"
            )
        )
        await runner.on_text_ready(db, document)
        await db.commit()
    return document_id


async def _jobs(factory: Factory, task: str) -> int:
    async with factory() as db:
        return int(
            await db.scalar(
                text("SELECT count(*) FROM procrastinate_jobs WHERE task_name = :t"), {"t": task}
            )
            or 0
        )


async def _clear_jobs(factory: Factory) -> None:
    async with factory() as db:
        await db.execute(text("DELETE FROM procrastinate_jobs"))
        await db.commit()


async def _automate(factory: Factory, document_id: uuid.UUID) -> None:
    async with factory() as db:
        await runner.automate(db, document_id, now=datetime.now(UTC))


async def _proceed(factory: Factory, document_id: uuid.UUID, data_dir: Path) -> None:
    async with factory() as db:
        await runner.proceed(db, document_id, now=datetime.now(UTC), layout=StorageLayout(data_dir))


async def _state(factory: Factory, document_id: uuid.UUID) -> tuple[str, int, str, list[str]]:
    async with factory() as db:
        document = await db.get_one(Document, document_id)
        run = await db.scalar(select(AutomationRun).where(AutomationRun.document_id == document_id))
        assert run is not None
        steps = [f"{s['step']}:{s['status']}" for s in run.steps]
        return document.state, document.privacy_class, run.status, steps


async def _full_ai(
    web: TestClient,
    factory: Factory,
    setup: Setup,
    fake: FakeProvider,
    data_dir: Path,
    answer: dict[str, Any],
) -> uuid.UUID:
    document_id = await _uploaded(web, factory, setup)
    assert await _jobs(factory, "automate_document") == 1
    await _automate(factory, document_id)
    assert (await _state(factory, document_id))[0] == "AI_PROCESSING"
    fake.answers = [answer]
    await _run(factory, str(document_id), setup.model_id, setup.instance_id)
    assert await _jobs(factory, "continue_automation") == 1
    await _proceed(factory, document_id, data_dir)
    return document_id


async def test_variant_d_suggest_approve_and_export(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    rule = _rule(
        web,
        setup,
        consequences=[{"kind": "add_tags", "ids": [4]}],
        suggest=_ai(setup),
        auto_approve={"enabled": True},
        auto_export=True,
    )
    document_id = await _full_ai(web, session_factory, setup, fake, data_dir, GOOD)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status) == ("EXPORTING", "done")
    assert steps == [
        "intake:done",
        "plan:done",
        "suggest:started",
        "suggest:done",
        "approve:done",
        "export:started",
    ]
    assert await _jobs(session_factory, "export_document") == 1
    revision = web.get(f"{DOCS}/{document_id}/revisions").json()[0]
    assert revision["content"]["tags"] == [3, 4]
    assert revision["provenance"]["tags.4"] == {"source": "automation", "rules": [rule["id"]]}
    assert revision["provenance"]["document_type"]["source"] == "ai"
    # Late or repeated jobs change nothing.
    await _automate(session_factory, document_id)
    await _proceed(session_factory, document_id, data_dir)
    assert await _jobs(session_factory, "export_document") == 1
    assert len(fake.requests) == 1


async def test_variant_b_approval_alone_does_not_export(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(web, setup, suggest=_ai(setup), auto_approve={"enabled": True})
    document_id = await _full_ai(web, session_factory, setup, fake, data_dir, GOOD)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status) == ("APPROVED", "done")
    assert steps[-1] == "approve:done"
    assert await _jobs(session_factory, "export_document") == 0


async def test_variant_c_export_after_the_users_approval(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(web, setup, suggest=_ai(setup), auto_export=True)
    document_id = await _full_ai(web, session_factory, setup, fake, data_dir, GOOD)
    state, _, status, _ = await _state(session_factory, document_id)
    assert (state, status) == ("REVIEW_REQUIRED", "approval_wait")
    assert await _jobs(session_factory, "export_document") == 0
    await _clear_jobs(session_factory)  # the worker ran the earlier jobs
    approved = web.post(f"{DOCS}/{document_id}/approval", json={"revision": 1}, headers=_csrf(web))
    assert approved.status_code == 200, approved.text
    assert await _jobs(session_factory, "continue_automation") == 1
    await _proceed(session_factory, document_id, data_dir)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status, steps[-1]) == ("EXPORTING", "done", "export:started")


async def test_variant_a_only_a_suggestion(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(web, setup, suggest=_ai(setup))
    document_id = await _full_ai(web, session_factory, setup, fake, data_dir, GOOD)
    state, _, status, _ = await _state(session_factory, document_id)
    assert (state, status) == ("REVIEW_REQUIRED", "done")


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ({"title": "Strom", "correspondent": 1}, "missing_fields"),
        ({**GOOD, "tags": [3, 999]}, "incomplete_suggestion"),
        ({**GOOD, "document_type": 2}, "document_type_not_allowed"),
    ],
)
async def test_strict_criteria_for_the_automatic_approval(
    answer: dict[str, Any],
    reason: str,
    web: TestClient,
    session_factory: Factory,
    fake: FakeProvider,
    data_dir: Path,
) -> None:
    setup = await _setup(web, session_factory)
    allowed_types = [9] if reason == "document_type_not_allowed" else []
    if allowed_types:
        async with session_factory() as db:
            from digarta.paperless.models import PaperlessConnection, PaperlessMetadata

            connection_id = await db.scalar(
                select(PaperlessConnection.id).where(PaperlessConnection.user_id == setup.user.id)
            )
            db.add(
                PaperlessMetadata(
                    connection_id=connection_id,
                    kind="document_type",
                    paperless_id=9,
                    name="Mahnung",
                    details={},
                )
            )
            await db.commit()
    _rule(
        web,
        setup,
        suggest=_ai(setup),
        auto_approve={"enabled": True, "document_types": allowed_types},
        auto_export=True,
    )
    document_id = await _full_ai(web, session_factory, setup, fake, data_dir, answer)
    state, _, status, _ = await _state(session_factory, document_id)
    assert (state, status) == ("REVIEW_REQUIRED", "approval_wait")
    async with session_factory() as db:
        run = await db.scalar(select(AutomationRun).where(AutomationRun.document_id == document_id))
    assert run is not None
    assert run.steps[-1] == {
        **run.steps[-1],
        "step": "approve",
        "status": "skipped",
        "reason": reason,
    }
    assert await _jobs(session_factory, "export_document") == 0


async def test_the_privacy_class_decides_before_any_ai_call(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    async with session_factory() as db:  # a class 3 (e.g. cloud) model
        await db.execute(
            update(AIModel).where(AIModel.id == setup.model_id).values(privacy_class=3)
        )
        await db.commit()
    _rule(web, setup, suggest=_ai(setup), auto_approve={"enabled": True}, auto_export=True)
    strict = web.post(
        RULES,
        json={
            "name": "Strom bleibt streng",
            "conditions": [{"kind": "text_contains", "text": "Stromrechnung"}],
            "actions": {"privacy_class": 1},
        },
        headers=_csrf(web),
    )
    assert strict.status_code == 201
    async with session_factory() as db:  # the upload itself would be class 3
        await db.execute(text("UPDATE system_settings SET default_document_class = 3"))
        await db.commit()
    document_id = await _uploaded(web, session_factory, setup)
    assert (await _state(session_factory, document_id))[1] == 3
    await _automate(session_factory, document_id)
    state, privacy_class, status, steps = await _state(session_factory, document_id)
    # The content rule raised the class; the class 3 model may not see it: nothing is sent,
    # no other model is tried and the class is not changed back.
    assert (state, privacy_class, status, steps[-1]) == (
        "READY_FOR_ANALYSIS",
        1,
        "stopped",
        "suggest:stopped",
    )
    assert fake.requests == []
    async with session_factory() as db:
        run = await db.scalar(select(AutomationRun).where(AutomationRun.document_id == document_id))
    assert run is not None
    assert run.steps[-1]["reason"] == "privacy_class"


async def test_a_revoked_permission_applies_at_execution(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(web, setup, suggest=_ai(setup), auto_approve={"enabled": True}, auto_export=True)
    document_id = await _uploaded(web, session_factory, setup)
    async with session_factory() as db:
        await db.execute(
            update(User).where(User.id == setup.user.id).values(automation_allowed=False)
        )
        await db.commit()
    await _automate(session_factory, document_id)
    state, _, status, _ = await _state(session_factory, document_id)
    assert (state, status) == ("READY_FOR_ANALYSIS", "done")  # no AI, no approval, no export
    assert fake.requests == []
    async with session_factory() as db:
        run = await db.scalar(select(AutomationRun).where(AutomationRun.document_id == document_id))
    assert run is not None
    blocked = run.steps[1]["blocked"]
    assert isinstance(blocked, list)
    assert {b["action"] for b in blocked} == {"ai", "approve", "export"}


async def test_rules_suggestion_with_automation_metadata(
    web: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    learned = web.post(
        "/api/v1/rules/learned",
        json={
            "instance_id": str(setup.instance_id),
            "conditions": [{"kind": "text_contains", "text": "Stromrechnung"}],
            "consequences": [
                {"kind": "set_correspondent", "id": 1},
                {"kind": "set_document_type", "id": 2},
            ],
        },
        headers=_csrf(web),
    )
    assert learned.status_code == 201, learned.text
    automation = _rule(
        web,
        setup,
        consequences=[{"kind": "add_tags", "ids": [4]}],
        suggest={"mode": "rules"},
        auto_approve={"enabled": True},
    )
    document_id = await _uploaded(web, session_factory, setup)
    await _automate(session_factory, document_id)
    await _proceed(session_factory, document_id, data_dir)
    state, _, status, _ = await _state(session_factory, document_id)
    assert (state, status) == ("APPROVED", "done")
    async with session_factory() as db:
        revision = await db.scalar(
            select(DocumentRevision).where(DocumentRevision.document_id == document_id)
        )
    assert revision is not None
    assert revision.source == "rules"
    assert (revision.content["correspondent"], revision.content["tags"]) == (1, [4])
    assert revision.provenance is not None
    assert revision.provenance["tags.4"] == {"source": "automation", "rules": [automation["id"]]}
    assert revision.provenance["document_type"]["source"] == "rule"


async def test_a_failed_ai_call_stops_the_run(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(web, setup, suggest=_ai(setup), auto_approve={"enabled": True}, auto_export=True)
    document_id = await _uploaded(web, session_factory, setup)
    await _automate(session_factory, document_id)
    fake.answers = [AIError(AIErrorCode.TIMEOUT)]
    await _run(session_factory, str(document_id), setup.model_id, setup.instance_id)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status, steps[-1]) == ("FAILED", "stopped", "suggest:stopped")
    # A manual retry is the user's: it does not start the automation again.
    await _clear_jobs(session_factory)
    retried = web.post(f"{DOCS}/{document_id}/retry", headers=_csrf(web))
    assert retried.status_code == 202, retried.text
    assert await _jobs(session_factory, "automate_document") == 0


async def test_documents_without_rules_and_the_log_api(
    web: TestClient,
    settings: Settings,
    session_factory: Factory,
    fake: FakeProvider,
    data_dir: Path,
) -> None:
    setup = await _setup(web, session_factory)
    plain = web.post(
        UPLOAD, files={"file": ("x.pdf", synthetic_pdf(), "application/pdf")}, headers=_csrf(web)
    ).json()["id"]
    assert web.get(f"{RULES}/runs/{plain}").json() is None
    _rule(web, setup, suggest=_ai(setup))
    document_id = await _uploaded(web, session_factory, setup)
    log = web.get(f"{RULES}/runs/{document_id}").json()
    assert log["status"] == "waiting"
    assert [s["step"] for s in log["steps"]] == ["intake"]
    with _client(settings, Clock(datetime.now(UTC))) as other:
        await _signed_in(other, session_factory)
        assert other.get(f"{RULES}/runs/{document_id}").status_code == 404


async def test_parallel_continuations_approve_and_export_once(
    web: TestClient, session_factory: Factory, fake: FakeProvider, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(web, setup, suggest=_ai(setup), auto_approve={"enabled": True}, auto_export=True)
    document_id = await _uploaded(web, session_factory, setup)
    await asyncio.gather(*(_automate(session_factory, document_id) for _ in range(3)))
    fake.answers = [GOOD]
    await _run(session_factory, str(document_id), setup.model_id, setup.instance_id)
    await asyncio.gather(*(_proceed(session_factory, document_id, data_dir) for _ in range(3)))
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status) == ("EXPORTING", "done")
    assert steps.count("approve:done") == 1
    assert steps.count("export:started") == 1
    assert await _jobs(session_factory, "export_document") == 1
    assert len(fake.requests) == 1
    async with session_factory() as db:
        approvals = await db.scalar(
            text("SELECT count(*) FROM document_approvals WHERE document_id = :d"),
            {"d": document_id},
        )
    assert approvals == 1


async def test_through_the_real_worker_jobs(
    web: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    """Upload -> text recognition -> automation -> suggestion from rules -> approval."""
    setup = await _setup(web, session_factory)
    web.post(
        "/api/v1/rules/learned",
        json={
            "instance_id": str(setup.instance_id),
            "conditions": [{"kind": "title_contains", "text": "scan"}],
            "consequences": [
                {"kind": "set_correspondent", "id": 1},
                {"kind": "set_document_type", "id": 2},
            ],
        },
        headers=_csrf(web),
    )
    _rule(web, setup, suggest={"mode": "rules"}, auto_approve={"enabled": True})
    response = web.post(
        UPLOAD,
        files={"file": ("scan.pdf", synthetic_pdf(), "application/pdf")},
        headers=setup.bearer,
    )
    document_id = uuid.UUID(response.json()["id"])
    await run_workers(get_settings(), wait=False)  # text recognition (holds the document lock)
    assert await _jobs(session_factory, "automate_document") == 1
    for _ in range(3):  # a running worker picks the follow-up jobs up one after another
        await run_workers(get_settings(), wait=False)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status) == ("APPROVED", "done")
    assert steps == ["intake:done", "plan:done", "suggest:done", "approve:done"]


async def test_metadata_only_and_a_permission_taken_back_before_approval(
    web: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(
        web,
        setup,
        consequences=[
            {"kind": "set_correspondent", "id": 1},
            {"kind": "set_document_type", "id": 2},
        ],
        suggest={"mode": "rules"},
        auto_approve={"enabled": True},
    )
    document_id = await _uploaded(web, session_factory, setup)
    await _automate(session_factory, document_id)
    async with session_factory() as db:  # the admin takes the permission back meanwhile
        await db.execute(
            update(User).where(User.id == setup.user.id).values(automation_allowed=False)
        )
        await db.commit()
    await _proceed(session_factory, document_id, data_dir)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status, steps[-1]) == ("REVIEW_REQUIRED", "done", "approve:skipped")
    revision = web.get(f"{DOCS}/{document_id}/revisions").json()[0]
    assert (revision["content"]["correspondent"], revision["content"]["document_type"]) == (1, 2)
    assert revision["provenance"]["correspondent"]["source"] == "automation"


async def test_an_unavailable_instance_stops_the_run(
    web: TestClient, session_factory: Factory, data_dir: Path
) -> None:
    setup = await _setup(web, session_factory)
    _rule(web, setup, suggest={"mode": "rules"})
    document_id = await _uploaded(web, session_factory, setup)
    async with session_factory() as db:  # the user removed the connection meanwhile
        await db.execute(text("DELETE FROM paperless_connections"))
        await db.commit()
    await _automate(session_factory, document_id)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status, steps[-1]) == ("READY_FOR_ANALYSIS", "stopped", "suggest:stopped")


# --- 0.8.0: OCR models in automations (ADR-0023) --------------------------------------------


async def test_an_automation_recognises_missing_text_before_the_suggestion(
    web: TestClient, session_factory: Factory, fake: FakeProvider, settings: Settings
) -> None:
    from digarta.documents.ocr import OcrRunner
    from digarta.processing.models import DocumentOcrPage, OcrRun

    setup = await _setup(web, session_factory)
    async with session_factory() as db:
        await db.execute(
            update(AIModel).where(AIModel.id == setup.model_id).values(ocr_enabled=True)
        )
        await db.commit()
    response = web.post(
        RULES,
        json={
            "name": "Scans lesen",
            "conditions": [
                {"kind": "api_key", "id": setup.key["id"]},
                {"kind": "missing_text"},
            ],
            "actions": {"ocr": {"model_id": str(setup.model_id), "scope": "missing"}},
        },
        headers=_csrf(web),
    )
    assert response.status_code == 201, response.text
    document_id = await _uploaded(web, session_factory, setup)
    async with session_factory() as db:  # the page had no text layer: Tesseract read it
        await db.execute(
            update(DocumentText).where(DocumentText.document_id == document_id).values(source="ocr")
        )
        await db.commit()
    await _clear_jobs(session_factory)
    await _automate(session_factory, document_id)
    state, _, status, steps = await _state(session_factory, document_id)
    assert (state, status) == ("READY_FOR_ANALYSIS", "ocr")
    assert steps[-1] == "ocr:started"
    async with session_factory() as db:
        run = await db.scalar(select(OcrRun).where(OcrRun.document_id == document_id))
    assert run is not None
    assert (run.origin, run.status) == ("automation", "queued")

    fake.ocr_answers = ["Rechnung Nr. 4711"]
    await _clear_jobs(session_factory)
    await OcrRunner(
        factory=session_factory,
        box=None,
        client=OutboundClient(Allowlist(), 5),
        settings=settings,
    ).run(run.id)
    assert await _jobs(session_factory, "automate_document") == 1  # continues with the new text
    await _clear_jobs(session_factory)
    await _automate(session_factory, document_id)
    _, _, status, steps = await _state(session_factory, document_id)
    assert status == "done"
    assert "ocr:done" in steps
    assert len(fake.ocr_requests) == 1  # OCR runs once per run, not again on the second plan
    async with session_factory() as db:
        stored = await db.scalar(
            select(DocumentOcrPage.text).where(DocumentOcrPage.document_id == document_id)
        )
    assert stored == "Rechnung Nr. 4711"


async def test_ocr_in_automations_needs_the_permission(
    web: TestClient, session_factory: Factory, fake: FakeProvider
) -> None:
    setup = await _setup(web, session_factory)
    async with session_factory() as db:
        await db.execute(
            update(AIModel).where(AIModel.id == setup.model_id).values(ocr_enabled=True)
        )
        await db.execute(
            update(User).where(User.id == setup.user.id).values(automation_allowed=False)
        )
        await db.commit()
    refused = web.post(
        RULES,
        json={
            "name": "Scans lesen",
            "conditions": [{"kind": "api_key", "id": setup.key["id"]}],
            "actions": {"ocr": {"model_id": str(setup.model_id)}},
        },
        headers=_csrf(web),
    )
    assert refused.status_code in (403, 409, 422), refused.text
    assert fake.ocr_requests == []
