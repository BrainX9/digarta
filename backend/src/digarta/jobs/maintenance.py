"""Periodic maintenance tasks."""

from datetime import UTC, datetime
from typing import Any, Final

import procrastinate
import structlog
from procrastinate import builtin_tasks
from procrastinate.job_context import JobContext
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from digarta.auth.sessions import purge_expired_sessions
from digarta.auth.throttle import purge_stale_throttles
from digarta.core.config import get_settings
from digarta.jobs.app import QUEUE_MAINTENANCE, app
from digarta.jobs.timeouts import with_timeout

log = structlog.get_logger(__name__)

# Five attempts in total with exponential backoff (2, 4, 8, 16 s). Note: Procrastinate's
# ``max_attempts`` counts *retries*, so 4 retries give 5 attempts.
MAINTENANCE_RETRY: Final = procrastinate.RetryStrategy(max_attempts=4, exponential_wait=2)
# A job counts as stalled when its worker has not sent a heartbeat for this long.
STALLED_AFTER_SECONDS: Final = 60


def session_factory(context: JobContext) -> async_sessionmaker[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = context.additional_context["session_factory"]
    return factory


@app.periodic(cron="*/15 * * * *", periodic_id="cleanup_auth_state")
@app.task(
    name="cleanup_auth_state",
    queue=QUEUE_MAINTENANCE,
    queueing_lock="cleanup_auth_state",
    retry=MAINTENANCE_RETRY,
    pass_context=True,
)
@with_timeout(60)
async def cleanup_auth_state(context: JobContext, timestamp: int) -> None:
    """Delete expired sessions and stale login throttling rows."""
    settings = get_settings()
    now = datetime.now(UTC)
    async with session_factory(context)() as db:
        sessions = await purge_expired_sessions(db, now=now, settings=settings)
        throttles = await purge_stale_throttles(db, now=now, settings=settings)
        await db.commit()
    await log.ainfo("auth state cleaned", sessions=sessions, throttles=throttles)


@app.periodic(cron="*/5 * * * *", periodic_id="recover_stalled_jobs")
@app.task(
    name="recover_stalled_jobs",
    queue=QUEUE_MAINTENANCE,
    queueing_lock="recover_stalled_jobs",
    pass_context=True,
)
@with_timeout(60)
async def recover_stalled_jobs(context: JobContext, timestamp: int) -> None:
    """Re-queue jobs whose worker died (no heartbeat). Basis of the reconciler (ADR-0002)."""
    manager = context.app.job_manager
    for job in await manager.get_stalled_jobs(seconds_since_heartbeat=STALLED_AFTER_SECONDS):
        await manager.retry_job(job)
        await log.awarning("stalled job re-queued", job_id=job.id, task=job.task_name)


@app.periodic(cron="17 3 * * *", periodic_id="remove_old_jobs")
@app.task(name="remove_old_jobs", queue=QUEUE_MAINTENANCE, pass_context=True)
@with_timeout(300)
async def remove_old_jobs(context: JobContext, timestamp: int) -> None:
    """Delete finished jobs after the retention period (document state keeps the outcome)."""
    kwargs: dict[str, Any] = {
        "max_hours": get_settings().job_retention_days * 24,
        "remove_failed": True,
        "remove_cancelled": True,
        "remove_aborted": True,
    }
    await builtin_tasks.remove_old_jobs(context, **kwargs)
