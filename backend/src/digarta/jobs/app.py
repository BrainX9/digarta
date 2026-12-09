"""Procrastinate application (ADR-0002): PostgreSQL is the job queue.

The connection is configured when the app is opened, not at import time, so importing
task modules never reads settings.
"""

from typing import Any, Final

import procrastinate
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

from digarta.core.config import Settings, get_settings

QUEUE_OCR: Final = "ocr"
QUEUE_AI: Final = "ai"
QUEUE_EXPORT: Final = "export"
QUEUE_MAINTENANCE: Final = "maintenance"
ALL_QUEUES: Final = (QUEUE_OCR, QUEUE_AI, QUEUE_EXPORT, QUEUE_MAINTENANCE)

POOL_MAX_SIZE: Final = 4


def libpq_url(settings: Settings) -> str:
    """Convert the SQLAlchemy URL (``postgresql+psycopg://``) to a libpq URL."""
    url = make_url(settings.database_url.get_secret_value()).set(drivername="postgresql")
    return url.render_as_string(hide_password=False)


def _pool_factory(**kwargs: Any) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        conninfo=libpq_url(get_settings()), min_size=1, max_size=POOL_MAX_SIZE, **kwargs
    )


app = procrastinate.App(
    connector=procrastinate.PsycopgConnector(pool_factory=_pool_factory),
    import_paths=[
        "digarta.jobs.maintenance",
        "digarta.documents.tasks",
        "digarta.paperless.tasks",
        "digarta.ai.tasks",
        "digarta.invoices.tasks",
        "digarta.rules.tasks",
        "digarta.documents.ocr_tasks",
    ],
)
