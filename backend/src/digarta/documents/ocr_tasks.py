"""Worker job for OCR models (0.8.0, ADR-0023), queue ``ocr`` (one job at a time)."""

import uuid

from procrastinate.job_context import JobContext

from digarta.core.config import get_settings
from digarta.documents.ocr import OcrRunner
from digarta.jobs.app import QUEUE_OCR, app
from digarta.jobs.maintenance import session_factory
from digarta.paperless.tasks import outbound_client, secret_box


@app.task(name="ocr_document", queue=QUEUE_OCR, pass_context=True)
async def ocr_document(context: JobContext, run_id: str) -> None:
    """Recognise the requested pages with the run's model. No automatic retries: a failure
    is shown with the run, and the user starts a new one."""
    settings = get_settings()
    await OcrRunner(
        factory=session_factory(context),
        box=secret_box(settings),
        client=outbound_client(settings),
        settings=settings,
    ).run(uuid.UUID(run_id))
