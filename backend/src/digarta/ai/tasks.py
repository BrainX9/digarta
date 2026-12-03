"""Worker job for AI suggestions (#32, queue ``ai``)."""

import uuid

from procrastinate.job_context import JobContext

from digarta.core.config import get_settings
from digarta.documents.suggestions import SuggestionRunner
from digarta.jobs.app import QUEUE_AI, app
from digarta.jobs.maintenance import session_factory
from digarta.paperless.tasks import outbound_client, secret_box


@app.task(name="suggest_metadata", queue=QUEUE_AI, pass_context=True)
async def suggest_metadata(
    context: JobContext, document_id: str, model_id: str, instance_id: str
) -> None:
    """Ask the model and store its valid suggestions as a revision. No retries: a failure
    sets FAILED (stage ai), and the user retries."""
    settings = get_settings()
    await SuggestionRunner(
        factory=session_factory(context),
        box=secret_box(settings),
        client=outbound_client(settings),
    ).run(uuid.UUID(document_id), uuid.UUID(model_id), uuid.UUID(instance_id))
