"""Test-only tasks, registered on the real Procrastinate app (imported by job tests)."""

import asyncio
import os

import procrastinate
from procrastinate.job_context import JobContext
from sqlalchemy import text

from digarta.jobs.app import QUEUE_AI, QUEUE_EXPORT, QUEUE_OCR, app
from digarta.jobs.maintenance import session_factory
from digarta.jobs.timeouts import with_timeout

CREATE_LOG = """
CREATE SCHEMA IF NOT EXISTS jobtest;
CREATE TABLE IF NOT EXISTS jobtest.log (
    id bigserial PRIMARY KEY,
    key text NOT NULL,
    event text NOT NULL,
    attempt int NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS jobtest.result (key text PRIMARY KEY);
"""


async def _log(context: JobContext, key: str, event: str) -> None:
    async with session_factory(context)() as db:
        await db.execute(
            text("INSERT INTO jobtest.log (key, event, attempt) VALUES (:k, :e, :a)"),
            {"k": key, "e": event, "a": context.job.attempts},
        )
        await db.commit()


@app.task(name="test_record", queue=QUEUE_AI, pass_context=True)
async def record(context: JobContext, key: str) -> None:
    await _log(context, key, "done")


@app.task(
    name="test_flaky",
    queue=QUEUE_AI,
    pass_context=True,
    retry=procrastinate.RetryStrategy(max_attempts=3, wait=0),  # up to four attempts
)
async def flaky(context: JobContext, key: str) -> None:
    await _log(context, key, "attempt")
    if context.job.attempts < 2:
        msg = "fails on purpose"
        raise RuntimeError(msg)


@app.task(
    name="test_too_slow",
    queue=QUEUE_AI,
    pass_context=True,
    retry=procrastinate.RetryStrategy(max_attempts=1, wait=0),  # one retry: two attempts
)
@with_timeout(0.2)
async def too_slow(context: JobContext, key: str) -> None:
    await _log(context, key, "start")
    await asyncio.sleep(5)
    await _log(context, key, "unreachable")


@app.task(name="test_interval", queue=QUEUE_AI, pass_context=True)
async def interval_ai(context: JobContext, key: str) -> None:
    await _log(context, key, "start")
    await asyncio.sleep(0.4)
    await _log(context, key, "end")


@app.task(name="test_interval_ocr", queue=QUEUE_OCR, pass_context=True)
async def interval_ocr(context: JobContext, key: str) -> None:
    await _log(context, key, "start")
    await asyncio.sleep(0.4)
    await _log(context, key, "end")


@app.task(name="test_slow_idempotent", queue=QUEUE_EXPORT, pass_context=True)
async def slow_idempotent(context: JobContext, key: str) -> None:
    """Idempotent pattern: the side effect is guarded by a unique key."""
    await _log(context, key, "start")
    await asyncio.sleep(float(os.environ.get("JOBTEST_SLOW_SECONDS", "0")))
    async with session_factory(context)() as db:
        await db.execute(
            text("INSERT INTO jobtest.result (key) VALUES (:k) ON CONFLICT DO NOTHING"), {"k": key}
        )
        await db.commit()
    await _log(context, key, "end")
