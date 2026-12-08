"""Worker jobs of automation rules (0.7.0, ADR-0019), queue ``ai`` (they only plan and start
work; the AI call and the export run in their own jobs)."""

import uuid
from datetime import UTC, datetime

from procrastinate.job_context import JobContext

from digarta.core.config import get_settings
from digarta.jobs.app import QUEUE_AI, app
from digarta.jobs.maintenance import session_factory
from digarta.rules import runner
from digarta.storage.layout import StorageLayout


@app.task(name="automate_document", queue=QUEUE_AI, pass_context=True)
async def automate_document(context: JobContext, document_id: str) -> None:
    """After text recognition: final privacy class and the configured suggestion."""
    async with session_factory(context)() as db:
        await runner.automate(db, uuid.UUID(document_id), now=datetime.now(UTC))


@app.task(name="continue_automation", queue=QUEUE_AI, pass_context=True)
async def continue_automation(context: JobContext, document_id: str) -> None:
    """After the suggestion (automatic approval) or an approval (automatic export)."""
    layout = StorageLayout(get_settings().data_dir)
    async with session_factory(context)() as db:
        await runner.proceed(db, uuid.UUID(document_id), now=datetime.now(UTC), layout=layout)
