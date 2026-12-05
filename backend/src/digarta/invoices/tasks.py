"""Worker jobs for the invoice cache (FR-58, ADR-0013)."""

import uuid
from datetime import UTC, datetime, timedelta

import structlog
from procrastinate.job_context import JobContext

from digarta.core.config import get_settings
from digarta.invoices import bulk, sync
from digarta.jobs.app import QUEUE_EXPORT, QUEUE_MAINTENANCE, app
from digarta.jobs.maintenance import session_factory
from digarta.jobs.timeouts import with_timeout
from digarta.paperless.tasks import outbound_client, secret_box

log = structlog.get_logger(__name__)


@app.task(name="sync_invoices", queue=QUEUE_EXPORT, pass_context=True)
async def sync_invoices(context: JobContext, connection_id: str) -> None:
    """Sync one connection's invoices. No retries: the periodic job tries again later."""
    settings = get_settings()
    await sync.sync(
        session_factory(context),
        uuid.UUID(connection_id),
        box=secret_box(settings),
        client=outbound_client(settings),
    )


@app.periodic(cron="*/15 * * * *", periodic_id="sync_stale_invoices")
@app.task(
    name="sync_stale_invoices",
    queue=QUEUE_MAINTENANCE,
    queueing_lock="sync_stale_invoices",
    pass_context=True,
)
@with_timeout(60)
async def sync_stale_invoices(context: JobContext, timestamp: int) -> None:
    settings = get_settings()
    requested = await sync.request_stale_syncs(
        session_factory(context),
        now=datetime.now(UTC),
        max_age=timedelta(minutes=settings.paperless_metadata_max_age_minutes),
    )
    await log.ainfo("stale invoice caches requested", connections=requested)


@app.task(name="run_bulk_operation", queue=QUEUE_EXPORT, pass_context=True)
async def run_bulk_operation(context: JobContext, operation_id: str) -> None:
    """Process a confirmed bulk status change (0.4.0); safe to run again after a restart."""
    settings = get_settings()
    await bulk.run(
        session_factory(context),
        uuid.UUID(operation_id),
        box=secret_box(settings),
        client=outbound_client(settings),
        now=datetime.now(UTC),
    )
