"""Enqueue jobs atomically with the state change that requires them (ADR-0002, ADR-0003)."""

from typing import Any

from procrastinate.tasks import Task
from sqlalchemy.ext.asyncio import AsyncSession


async def defer_in_transaction(
    session: AsyncSession,
    task: Task[Any, Any, Any],
    *,
    queueing_lock: str | None = None,
    lock: str | None = None,
    **task_kwargs: Any,
) -> int:
    """Insert the job through the session's connection.

    The job becomes visible to workers only when the session commits; on rollback it
    disappears together with the state change.
    """
    connection = await session.connection()
    raw = (await connection.get_raw_connection()).driver_connection
    configured = task.configure(connection=raw, queueing_lock=queueing_lock, lock=lock)
    job_id: int = await configured.defer_async(**task_kwargs)
    return job_id
