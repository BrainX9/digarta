"""Worker subprocess for restart tests: real worker plus the test tasks."""

import asyncio

from digarta.core.config import Settings
from digarta.jobs.worker import run_workers
from tests.integration import job_tasks  # noqa: F401 - registers the test tasks

if __name__ == "__main__":
    asyncio.run(run_workers(Settings(), heartbeat_seconds=1, stalled_worker_timeout=3))
