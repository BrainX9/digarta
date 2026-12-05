"""Worker process: one loop for OCR (``DIGARTA_OCR_CONCURRENCY``, default 1), one for the rest."""

import asyncio
import signal
import tempfile
import time
from pathlib import Path
from typing import Any, Final

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from digarta.core.config import Settings
from digarta.core.db import create_engine, create_session_factory
from digarta.documents.tasks import defer_reconcile_at_start
from digarta.jobs.app import QUEUE_AI, QUEUE_EXPORT, QUEUE_MAINTENANCE, QUEUE_OCR, app

log = structlog.get_logger(__name__)

# Notifications (LISTEN/NOTIFY) wake the worker; polling is only a safety net.
FETCH_POLLING_SECONDS: Final = 30.0
# Health check without Python or a new database connection (0.4.0): while the database answers,
# the worker writes the current time into this file; the container check only reads its age.
HEARTBEAT_FILE: Final = Path(tempfile.gettempdir()) / "digarta-worker-heartbeat"
HEARTBEAT_EVERY_SECONDS: Final = 15.0
SHUTDOWN_GRACE_SECONDS: Final = 25.0


async def run_workers(
    settings: Settings,
    *,
    wait: bool = True,
    heartbeat_seconds: float = 10.0,
    stalled_worker_timeout: float = 30.0,
) -> None:
    """Run the workers until SIGTERM/SIGINT (``wait=True``) or until the queues are empty."""
    engine = create_engine(settings)
    context: dict[str, Any] = {"session_factory": create_session_factory(engine)}

    async def worker_loop(name: str, queues: list[str], concurrency: int) -> None:
        await app.run_worker_async(
            name=name,
            queues=queues,
            concurrency=concurrency,
            wait=wait,
            install_signal_handlers=False,  # handled below for both loops together
            fetch_job_polling_interval=FETCH_POLLING_SECONDS,
            update_heartbeat_interval=heartbeat_seconds,
            stalled_worker_timeout=stalled_worker_timeout,
            shutdown_graceful_timeout=SHUTDOWN_GRACE_SECONDS,
            additional_context=context,
        )

    heartbeat = asyncio.create_task(_heartbeat(engine))
    try:
        async with app.open_async():
            loops = [
                asyncio.create_task(worker_loop("ocr", [QUEUE_OCR], settings.ocr_concurrency)),
                asyncio.create_task(
                    worker_loop(
                        "general",
                        [QUEUE_AI, QUEUE_EXPORT, QUEUE_MAINTENANCE],
                        settings.worker_concurrency,
                    )
                ),
            ]
            _stop_on_signals(loops)
            await defer_reconcile_at_start()
            await log.ainfo("workers started", concurrency=settings.worker_concurrency)
            await asyncio.gather(*loops)
    except asyncio.CancelledError:
        await log.ainfo("workers stopped")
    finally:
        heartbeat.cancel()
        await engine.dispose()


async def beat(engine: AsyncEngine, path: Path = HEARTBEAT_FILE) -> bool:
    """Write the heartbeat file if the database answers (one query on a pooled connection)."""
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception:  # any database problem means "not healthy"
        return False
    await asyncio.to_thread(path.write_text, str(int(time.time())), encoding="ascii")
    return True


async def _heartbeat(engine: AsyncEngine) -> None:
    while True:
        await beat(engine)
        await asyncio.sleep(HEARTBEAT_EVERY_SECONDS)


def _stop_on_signals(loops: list[asyncio.Task[None]]) -> None:
    loop = asyncio.get_running_loop()

    def stop() -> None:
        for task in loops:
            task.cancel()  # Procrastinate finishes running jobs within the grace period

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop)
