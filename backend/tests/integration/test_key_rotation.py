"""``digarta rotate-key`` (ADR-0005, #39) against PostgreSQL."""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from digarta import cli
from digarta.ai import admin
from digarta.ai.models import AIProviderRecord
from digarta.audit.models import AuditEvent
from digarta.core.crypto import SecretBox, generate_key, read_key_file
from digarta.core.db import create_session_factory
from digarta.paperless import connections
from digarta.paperless.models import PaperlessConnection, PaperlessInstance
from digarta.users.models import User

pytestmark = pytest.mark.integration


def _key(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.write_text(generate_key() + "\n")
    return path


def _run[T](database_url: str, coro_factory: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def go() -> T:
        engine = create_async_engine(database_url)
        try:
            async with create_session_factory(engine)() as db:
                return await coro_factory(db)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def _seed(database_url: str, box: SecretBox) -> None:
    async def seed(db: AsyncSession) -> None:
        await db.execute(delete(PaperlessInstance))
        await db.execute(delete(AIProviderRecord))
        user = User(
            username=f"rot-{uuid.uuid4().hex[:8]}", display_name="", password_hash="x", role="user"
        )
        instance = PaperlessInstance(id=uuid.uuid7(), name="Heim", base_url="http://paperless:8000")
        db.add_all([user, instance])
        await db.flush()
        db.add(
            PaperlessConnection(
                id=uuid.uuid7(),
                user_id=user.id,
                instance_id=instance.id,
                token_ciphertext=box.encrypt(
                    "token-1", connections.associated_data(user.id, instance.id)
                ),
                key_id=box.key_id,
            )
        )
        provider_id = uuid.uuid7()
        db.add(
            AIProviderRecord(
                id=provider_id,
                name="Cloud",
                kind="openai_compatible",
                base_url="https://x.example/v1",
                external=True,
                enabled=True,
                api_key_ciphertext=box.encrypt("sk-1", admin.associated_data(provider_id)),
                key_id=box.key_id,
            )
        )
        db.add(
            AIProviderRecord(
                id=uuid.uuid7(),
                name="Lokal",
                kind="ollama",
                base_url="http://ollama:11434",
                external=False,
                enabled=True,
            )
        )
        await db.commit()

    _run(database_url, seed)


def _secrets(database_url: str, box: SecretBox) -> list[str]:
    async def load(db: AsyncSession) -> list[str]:
        out: list[str] = []
        for c in await db.scalars(select(PaperlessConnection)):
            out.append(
                box.decrypt(
                    c.token_ciphertext,
                    c.key_id,
                    connections.associated_data(c.user_id, c.instance_id),
                )
            )
        for p in await db.scalars(
            select(AIProviderRecord).where(AIProviderRecord.key_id.is_not(None))
        ):
            out.append(
                box.decrypt(
                    p.api_key_ciphertext or b"", p.key_id or "", admin.associated_data(p.id)
                )
            )
        return sorted(out)

    return _run(database_url, load)


def test_rotate_key(
    database_url: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old_path, new_path = _key(tmp_path, "old.key"), _key(tmp_path, "new.key")
    old, new = read_key_file(old_path), read_key_file(new_path)
    _seed(database_url, old)
    monkeypatch.setenv("DIGARTA_SECRET_KEY_FILE", str(old_path))

    assert cli.main(["rotate-key", "--new-key-file", str(new_path)]) == 0
    assert "re-encrypted 2 secrets (0 already" in capsys.readouterr().out
    assert _secrets(database_url, new) == ["sk-1", "token-1"]
    # Repeated run (for example after an interruption): nothing left to do.
    assert cli.main(["rotate-key", "--new-key-file", str(new_path)]) == 0
    assert "re-encrypted 0 secrets (2 already" in capsys.readouterr().out
    actions = _run(
        database_url,
        lambda db: db.scalars(
            select(AuditEvent.action).where(AuditEvent.action == "secret_key.rotate")
        ),
    )
    assert len(list(actions)) >= 2

    # A secret readable with neither key: nothing changes.
    third = _key(tmp_path, "third.key")
    monkeypatch.setenv("DIGARTA_SECRET_KEY_FILE", str(third))
    assert cli.main(["rotate-key", "--new-key-file", str(_key(tmp_path, "fourth.key"))]) == 1
    assert "nothing was changed" in capsys.readouterr().err
    assert _secrets(database_url, new) == ["sk-1", "token-1"]


def test_rotate_key_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    key = _key(tmp_path, "a.key")
    monkeypatch.delenv("DIGARTA_SECRET_KEY_FILE", raising=False)
    assert cli.main(["rotate-key", "--new-key-file", str(key)]) == 2
    assert "not set" in capsys.readouterr().err
    monkeypatch.setenv("DIGARTA_SECRET_KEY_FILE", str(key))
    assert cli.main(["rotate-key", "--new-key-file", str(key)]) == 2
    assert "is the current key" in capsys.readouterr().err
    assert cli.main(["rotate-key", "--new-key-file", str(tmp_path / "missing.key")]) == 2
    assert "cannot read" in capsys.readouterr().err
