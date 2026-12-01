"""Alembic environment: async engine, URL from the validated DIGARTA settings."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

from digarta.core.config import Settings
from digarta.core.models import include_in_autogenerate
from digarta.models import Base

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        include_object=include_in_autogenerate,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_online() -> None:
    url = Settings().database_url.get_secret_value()  # values come from the environment
    engine = create_async_engine(url, poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    msg = "offline (SQL script) migrations are not supported"
    raise SystemExit(msg)
asyncio.run(_run_online())
