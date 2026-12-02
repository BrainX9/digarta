"""Worker subprocess whose document processing is slowed down (kill test of #20)."""

import asyncio
import os
from typing import Any

from digarta.core.config import Settings
from digarta.documents import tasks
from digarta.jobs.worker import run_workers
from digarta.storage.files import verify_original as _real_verify


async def _slow_verify(*args: Any, **kwargs: Any) -> None:
    await asyncio.sleep(float(os.environ.get("DOCTEST_SLOW_SECONDS", "0")))
    await _real_verify(*args, **kwargs)


vars(tasks)["verify_original"] = _slow_verify

if __name__ == "__main__":
    asyncio.run(run_workers(Settings(), heartbeat_seconds=1, stalled_worker_timeout=3))
