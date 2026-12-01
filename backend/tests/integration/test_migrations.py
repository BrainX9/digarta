"""Migrations run up and down, and match the SQLAlchemy models."""

import asyncio

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, inspect
from sqlalchemy.ext.asyncio import AsyncEngine

from digarta.models import Base
from tests.integration.conftest import alembic_config

pytestmark = pytest.mark.integration

APP_TABLES = {"users", "audit_log", "sessions", "login_throttle"}


def _tables(connection: Connection) -> set[str]:
    return set(inspect(connection).get_table_names())


async def test_upgrade_downgrade_upgrade(engine: AsyncEngine) -> None:
    config = alembic_config()
    # env.py runs its own event loop, so Alembic commands run in a worker thread.
    await asyncio.to_thread(command.downgrade, config, "base")
    async with engine.connect() as connection:
        remaining = await connection.run_sync(_tables)
    assert remaining & APP_TABLES == set()

    await asyncio.to_thread(command.upgrade, config, "head")
    async with engine.connect() as connection:
        assert await connection.run_sync(_tables) >= APP_TABLES


async def test_models_match_migrations(engine: AsyncEngine) -> None:
    def diff(connection: Connection) -> list[object]:
        context = MigrationContext.configure(connection)
        return list(compare_metadata(context, Base.metadata))

    async with engine.connect() as connection:
        assert await connection.run_sync(diff) == []
