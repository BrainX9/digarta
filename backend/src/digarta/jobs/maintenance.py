"""Periodic maintenance tasks."""

import asyncio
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
from digarta.documents.retention import purge_expired
from digarta.ingestion.throttle import purge_stale_upload_throttles
from digarta.jobs.app import QUEUE_MAINTENANCE, app
from digarta.jobs.timeouts import with_timeout
from digarta.paperless.connections import purge_stale_check_throttles
from digarta.storage.files import purge_stale_tmp
from digarta.storage.layout import StorageLayout

log = structlog.get_logger(__name__)

# Five attempts in total with exponential backoff (2, 4, 8, 16 s). Note: Procrastinate's
# ``max_attempts`` counts *retries*, so 4 retries give 5 attempts.
MAINTENANCE_RETRY: Final = procrastinate.RetryStrategy(max_attempts=4, exponential_wait=2)
# A job counts as stalled when its worker has not sent a heartbeat for this long.
STALLED_AFTER_SECONDS: Final = 60
# Leftovers of interrupted writes in the storage tmp directory are removed after this long.
STALE_TMP_SECONDS: Final = 24 * 60 * 60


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
    """Delete expired sessions and stale login, upload and token check throttling rows."""
    settings = get_settings()
    now = datetime.now(UTC)
    async with session_factory(context)() as db:
        sessions = await purge_expired_sessions(db, now=now, settings=settings)
        throttles = await purge_stale_throttles(db, now=now, settings=settings)
        uploads = await purge_stale_upload_throttles(db, now=now, settings=settings)
        checks = await purge_stale_check_throttles(db, now=now, settings=settings)
        await db.commit()
    await log.ainfo(
        "auth state cleaned",
        sessions=sessions,
        throttles=throttles,
        upload_throttles=uploads,
        paperless_check_throttles=checks,
    )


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


@app.periodic(cron="7 * * * *", periodic_id="cleanup_storage_tmp")
@app.task(
    name="cleanup_storage_tmp",
    queue=QUEUE_MAINTENANCE,
    queueing_lock="cleanup_storage_tmp",
    retry=MAINTENANCE_RETRY,
)
@with_timeout(300)
async def cleanup_storage_tmp(timestamp: int) -> None:
    """Delete ``*.part`` files left behind by interrupted writes."""
    layout = StorageLayout(get_settings().data_dir)
    removed = await asyncio.to_thread(purge_stale_tmp, layout, older_than_seconds=STALE_TMP_SECONDS)
    await log.ainfo("storage tmp cleaned", removed=removed)


@app.periodic(cron="23 * * * *", periodic_id="purge_expired_documents")
@app.task(
    name="purge_expired_documents",
    queue=QUEUE_MAINTENANCE,
    queueing_lock="purge_expired_documents",
    retry=MAINTENANCE_RETRY,
    pass_context=True,
)
@with_timeout(600)
async def purge_expired_documents(context: JobContext, timestamp: int) -> None:
    """Delete the content of documents finished longer than the retention period (FR-54)."""
    settings = get_settings()
    purged = await purge_expired(
        session_factory(context),
        StorageLayout(settings.data_dir),
        retention_days=settings.retention_days,
        now=datetime.now(UTC),
    )
    await log.ainfo("expired documents purged", purged=purged)
