"""Default tag per Paperless-ngx instance (0.7.0, ADR-0020) against a simulated Paperless-ngx:
found or created right before the export, other tags kept, errors stop the export before any
upload, and parallel exports create the tag only once."""

import asyncio
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.audit.models import AuditEvent
from digarta.core.crypto import SecretBox
from digarta.documents import export as export_module
from digarta.paperless.models import PaperlessInstance
from digarta.paperless.tags import TagError, ensure_tag
from digarta.users.models import Role
from tests.integration.test_api_keys_api import _signed_in
from tests.integration.test_auth_api import _csrf
from tests.integration.test_export import (
    TOKEN,
    FakePaperless,
    _approved,
    _clean,
    _export,
    _exports,
    _outbound,
    _run_until_done,
    _state,
    box,
    clock,
    key_file,
    settings,
    web,
)
from tests.integration.test_upload_api import _client

pytestmark = pytest.mark.integration

__all__ = ["_clean", "box", "clock", "key_file", "settings", "web"]

Factory = async_sessionmaker[AsyncSession]
DOCS = "/api/v1/documents"


@dataclass
class TagPaperless(FakePaperless):
    """Adds tags: GET with ``name__iexact``, POST to create (``tag_mode``: ok, forbidden)."""

    tags: dict[int, dict[str, Any]] = field(default_factory=dict)
    tag_mode: str = "ok"
    tag_posts: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/api/tags/":
            if request.headers.get("authorization") != f"Token {TOKEN}":
                return httpx2.Response(401)
            if request.method == "POST":
                body = json.loads(request.content)
                self.tag_posts.append(body)
                if self.tag_mode == "forbidden":
                    return httpx2.Response(403)
                tag_id = 500 + len(self.tags)
                self.tags[tag_id] = {"id": tag_id, **body}
                return httpx2.Response(201, content=json.dumps(self.tags[tag_id]))
            wanted = request.url.params["name__iexact"].casefold()
            found = [t for t in self.tags.values() if str(t["name"]).casefold() == wanted]
            return httpx2.Response(200, content=json.dumps({"count": len(found), "results": found}))
        return super().__call__(request)


@pytest.fixture
def paperless() -> TagPaperless:
    return TagPaperless()


@pytest.fixture
def runner(
    session_factory: Factory, box: SecretBox, paperless: TagPaperless, data_dir: Any
) -> export_module.ExportRunner:
    from digarta.storage.layout import StorageLayout

    return export_module.ExportRunner(
        factory=session_factory,
        box=box,
        client=_outbound(paperless),
        layout=StorageLayout(data_dir),
    )


@pytest.fixture
def admin(settings: Any, clock: Any) -> Iterator[TestClient]:
    with _client(settings, clock) as client:
        yield client


async def _configure(factory: Factory, name: str | None, enabled: bool = True) -> None:
    async with factory() as db:
        await db.execute(
            update(PaperlessInstance).values(default_tag_enabled=enabled, default_tag_name=name)
        )
        await db.commit()


def _tags_sent(paperless: TagPaperless) -> list[str]:
    body = paperless.posts[-1].read().decode(errors="replace")
    return [
        part.split("\r\n\r\n", 1)[1].split("\r\n", 1)[0]
        for part in body.split("--")
        if 'name="tags"' in part
    ]


async def _transfer(web: TestClient, runner: export_module.ExportRunner, document_id: str) -> None:
    assert _export(web, document_id).status_code == 202
    await _run_until_done(runner, document_id)


async def test_without_a_default_tag_nothing_changes(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: TagPaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    await _transfer(web, runner, document_id)
    assert (await _state(session_factory, document_id))[0] == "COMPLETED"
    assert _tags_sent(paperless) == ["3"]
    assert paperless.tag_posts == []


async def test_an_existing_tag_is_added_to_the_approved_ones(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: TagPaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    paperless.tags[42] = {"id": 42, "name": "Aus DIGARTA"}
    await _configure(session_factory, "aus digarta")  # case does not matter
    await _transfer(web, runner, document_id)
    assert (await _state(session_factory, document_id))[0] == "COMPLETED"
    assert sorted(_tags_sent(paperless)) == ["3", "42"]
    assert paperless.tag_posts == []


async def test_a_missing_tag_is_created_once_without_owner(
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: TagPaperless,
) -> None:
    first = await _approved(web, session_factory, engine, box)
    await _configure(session_factory, "  DIGARTA​ ")
    await _transfer(web, runner, first)
    assert paperless.tag_posts == [{"name": "DIGARTA", "owner": None, "matching_algorithm": 0}]
    assert sorted(_tags_sent(paperless)) == ["3", "500"]


async def test_parallel_exports_create_the_tag_only_once(
    session_factory: Factory, paperless: TagPaperless
) -> None:
    instance_id = uuid.uuid4()
    client = _outbound(paperless)

    async def one() -> int:
        async with session_factory() as db:
            tag = await ensure_tag(
                db,
                client,
                instance_id=instance_id,
                base_url="http://paperless:8000",
                token=TOKEN,
                name="DIGARTA",
            )
            await asyncio.sleep(0.05)  # hold the lock a moment, like an export would
            await db.commit()
            return tag

    results = await asyncio.gather(*(one() for _ in range(4)))
    assert set(results) == {500}
    assert len(paperless.tag_posts) == 1


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ("forbidden", "default_tag_forbidden"),
        ("ambiguous", "default_tag_ambiguous"),
        ("empty", "default_tag_invalid"),
    ],
)
async def test_problems_stop_the_export_before_the_upload(
    setup: str,
    code: str,
    web: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
    runner: export_module.ExportRunner,
    paperless: TagPaperless,
) -> None:
    document_id = await _approved(web, session_factory, engine, box)
    if setup == "forbidden":
        paperless.tag_mode = "forbidden"
        await _configure(session_factory, "DIGARTA")
    elif setup == "ambiguous":
        paperless.tags[1] = {"id": 1, "name": "DIGARTA"}
        paperless.tags[2] = {"id": 2, "name": "digarta"}
        await _configure(session_factory, "DIGARTA")
    else:
        await _configure(session_factory, "   ")
    await _transfer(web, runner, document_id)
    state, error, _, _ = await _state(session_factory, document_id)
    assert (state, error) == ("FAILED", code)
    assert paperless.posts == []  # nothing was uploaded
    assert await _exports(session_factory, document_id) == []
    if setup == "forbidden":
        # Fixed in Paperless-ngx (the tag exists now): the retry uploads exactly once.
        paperless.tags[7] = {"id": 7, "name": "DIGARTA"}
        retried = web.post(f"{DOCS}/{document_id}/retry", headers=_csrf(web))
        assert retried.status_code == 202, retried.text
        await _run_until_done(runner, document_id)
        # The reconciliation finds nothing uploaded: approved again, then a normal transfer.
        assert (await _state(session_factory, document_id))[0] == "APPROVED"
        await _transfer(web, runner, document_id)
        assert (await _state(session_factory, document_id))[0] == "COMPLETED"
        assert len(paperless.posts) == 1
        assert sorted(_tags_sent(paperless)) == ["3", "7"]


async def test_tag_errors_are_reported_as_codes(
    paperless: TagPaperless, session_factory: Factory
) -> None:
    async with session_factory() as db:
        with pytest.raises(TagError) as rejected:
            await ensure_tag(
                db,
                _outbound(paperless),
                instance_id=uuid.uuid4(),
                base_url="http://paperless:8000",
                token="wrong",
                name="DIGARTA",
            )
    assert rejected.value.code == "token_rejected"


async def test_admins_configure_the_tag(
    web: TestClient,
    admin: TestClient,
    session_factory: Factory,
    engine: AsyncEngine,
    box: SecretBox,
) -> None:
    await _approved(web, session_factory, engine, box)
    async with session_factory() as db:
        instance_id = await db.scalar(select(PaperlessInstance.id))
    url = f"/api/v1/admin/paperless-instances/{instance_id}/default-tag"
    assert web.get(url).status_code == 403  # users may not
    await _signed_in(admin, session_factory, role=Role.ADMIN)
    assert admin.get(url).json() == {"enabled": False, "name": ""}
    missing = admin.put(url, json={"enabled": True, "name": " "}, headers=_csrf(admin))
    assert missing.status_code == 422
    saved = admin.put(url, json={"enabled": True, "name": " Aus DIGARTA "}, headers=_csrf(admin))
    assert saved.json() == {"enabled": True, "name": "Aus DIGARTA"}
    assert (
        admin.get(f"/api/v1/admin/paperless-instances/{uuid.uuid4()}/default-tag").status_code
        == 404
    )
    async with session_factory() as db:
        event = await db.scalar(
            select(AuditEvent).where(AuditEvent.action == "paperless_instance.default_tag")
        )
    assert event is not None
    assert event.object_id == str(instance_id)
    _ = datetime.now(UTC)
