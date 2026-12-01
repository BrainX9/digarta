"""`digarta serve` migrations and `digarta healthcheck worker` against PostgreSQL."""

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from digarta import cli

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


def test_migrate_is_idempotent(database_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(BACKEND_DIR)  # alembic.ini is resolved relative to the working directory
    cli._migrate()
    cli._migrate()


async def test_healthcheck_worker_needs_recent_heartbeat(
    database_url: str, engine: AsyncEngine
) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text("UPDATE procrastinate_workers SET last_heartbeat = now() - interval '1 hour'")
        )
    assert not cli._check_worker()
    async with engine.begin() as connection:
        await connection.execute(text("INSERT INTO procrastinate_workers DEFAULT VALUES"))
    assert cli._check_worker()
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM procrastinate_workers"))
