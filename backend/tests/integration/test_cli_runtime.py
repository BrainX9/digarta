"""`digarta serve` migrations and the worker heartbeat against PostgreSQL."""

import os
import time
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from digarta import cli
from digarta.jobs import worker

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


def test_migrate_is_idempotent(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(BACKEND_DIR)  # alembic.ini is resolved relative to the working directory
    cli._migrate()
    cli._migrate()


async def test_worker_heartbeat_file(
    engine: AsyncEngine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    beat = tmp_path / "beat"
    assert await worker.beat(engine, beat)
    assert beat.read_text().isdigit()
    broken = create_async_engine("postgresql+psycopg://x:y@127.0.0.1:1/none")
    assert not await worker.beat(broken, tmp_path / "missing")
    assert not (tmp_path / "missing").exists()
    await broken.dispose()

    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    assert not cli._check_worker()  # no file yet
    (tmp_path / "digarta-worker-heartbeat").write_text("1")
    assert cli._check_worker()
    old = time.time() - 600
    os.utime(tmp_path / "digarta-worker-heartbeat", (old, old))
    assert not cli._check_worker()
