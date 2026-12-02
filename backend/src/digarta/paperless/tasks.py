"""Worker jobs for the Paperless-ngx metadata cache (#27)."""

import uuid
from datetime import UTC, datetime, timedelta

import structlog
from procrastinate.job_context import JobContext

from digarta.core.config import Settings, get_settings
from digarta.core.crypto import SecretBox, SecretKeyError, load_secret_box
from digarta.jobs.app import QUEUE_EXPORT, QUEUE_MAINTENANCE, app
from digarta.jobs.maintenance import session_factory
from digarta.jobs.timeouts import with_timeout
from digarta.outbound.client import OutboundClient
from digarta.paperless import cache

log = structlog.get_logger(__name__)


def secret_box(settings: Settings) -> SecretBox | None:
    try:
        return load_secret_box(settings.secret_key_file)
    except SecretKeyError:
        return None


def outbound_client(settings: Settings) -> OutboundClient:
    """Replaced in tests with a client on a fake network."""
    return OutboundClient(
        allowlist=settings.outbound_allowlist, timeout_seconds=settings.outbound_timeout_seconds
    )


@app.task(name="refresh_paperless_metadata", queue=QUEUE_EXPORT, pass_context=True)
async def refresh_paperless_metadata(context: JobContext, connection_id: str) -> None:
    """Fetch a connection's metadata. No retries: the periodic job tries again later."""
    settings = get_settings()
    await cache.refresh(
        session_factory(context),
        uuid.UUID(connection_id),
        box=secret_box(settings),
        client=outbound_client(settings),
    )


@app.periodic(cron="*/15 * * * *", periodic_id="refresh_stale_paperless_metadata")
@app.task(
    name="refresh_stale_paperless_metadata",
    queue=QUEUE_MAINTENANCE,
    queueing_lock="refresh_stale_paperless_metadata",
    pass_context=True,
)
@with_timeout(60)
async def refresh_stale_paperless_metadata(context: JobContext, timestamp: int) -> None:
    settings = get_settings()
    requested = await cache.request_stale_refreshes(
        session_factory(context),
        now=datetime.now(UTC),
        max_age=timedelta(minutes=settings.paperless_metadata_max_age_minutes),
    )
    await log.ainfo("stale paperless metadata requested", connections=requested)
