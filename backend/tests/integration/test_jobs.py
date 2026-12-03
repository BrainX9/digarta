"""Job queue behaviour against PostgreSQL: transactions, locks, retries, timeouts, restarts."""

import asyncio
import os
import signal
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from procrastinate.exceptions import AlreadyEnqueued
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from digarta.auth.models import LoginThrottle, Session
from digarta.core.config import get_settings
from digarta.jobs import maintenance
from digarta.jobs.enqueue import defer_in_transaction
from digarta.jobs.worker import run_workers
from digarta.users.models import User
from tests.integration import job_tasks

pytestmark = pytest.mark.integration

Factory = async_sessionmaker[AsyncSession]
BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
async def _job_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        for statement in job_tasks.CREATE_LOG.split(";"):
            if statement.strip():
                await connection.execute(text(statement))
        await connection.execute(text("DELETE FROM procrastinate_jobs"))


def _key() -> str:
    return uuid.uuid4().hex


async def _defer(factory: Factory, task: Any, **kwargs: Any) -> int:
    async with factory() as db:
        job_id = await defer_in_transaction(db, task, **kwargs)
        await db.commit()
        return job_id


async def _drain() -> None:
    """One pass: run the workers until no job can be fetched right now."""
    await run_workers(get_settings(), wait=False)


async def _drain_all(engine: AsyncEngine, rounds: int = 10) -> None:
    """Repeat passes: jobs waiting for a lock or a retry are skipped by a single pass."""
    for _ in range(rounds):
        await _drain()
        async with engine.connect() as connection:
            pending = await connection.scalar(
                text("SELECT count(*) FROM procrastinate_jobs WHERE status IN ('todo', 'doing')")
            )
        if not pending:
            return
    pytest.fail("jobs still pending after draining")


async def _jobs(engine: AsyncEngine, task_name: str) -> list[tuple[str, int]]:
    """Status and number of runs (Procrastinate stores runs; in a task, attempts is 0-based)."""
    async with engine.connect() as connection:
        rows = await connection.execute(
            text(
                "SELECT status, attempts FROM procrastinate_jobs WHERE task_name = :t ORDER BY id"
            ),
            {"t": task_name},
        )
        return [(row.status, row.attempts) for row in rows]


async def _events(engine: AsyncEngine, key: str) -> list[tuple[str, int, datetime]]:
    async with engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT event, attempt, at FROM jobtest.log WHERE key = :k ORDER BY id"),
            {"k": key},
        )
        return [(row.event, row.attempt, row.at) for row in rows]


async def test_enqueue_is_part_of_the_transaction(
    session_factory: Factory, engine: AsyncEngine
) -> None:
    async with session_factory() as db:
        db.add(User(username=f"tx-{_key()}"))
        await defer_in_transaction(db, job_tasks.record, key="rolled-back")
        await db.rollback()
    assert await _jobs(engine, "test_record") == []

    username = f"tx-{_key()}"
    async with session_factory() as db:
        db.add(User(username=username))
        await defer_in_transaction(db, job_tasks.record, key="committed")
        await db.commit()
    assert await _jobs(engine, "test_record") == [("todo", 0)]
    async with session_factory() as db:
        assert await db.scalar(select(func.count()).where(User.username == username)) == 1


async def test_job_runs_and_succeeds(session_factory: Factory, engine: AsyncEngine) -> None:
    key = _key()
    await _defer(session_factory, job_tasks.record, key=key)
    await _drain()
    assert await _jobs(engine, "test_record") == [("succeeded", 1)]
    assert [e for e, _, _ in await _events(engine, key)] == ["done"]


async def test_queueing_lock_prevents_duplicate_enqueue(session_factory: Factory) -> None:
    await _defer(session_factory, job_tasks.record, key="a", queueing_lock="document-1")
    with pytest.raises(AlreadyEnqueued):
        await _defer(session_factory, job_tasks.record, key="b", queueing_lock="document-1")


async def test_jobs_with_same_lock_never_overlap(
    session_factory: Factory, engine: AsyncEngine
) -> None:
    keys = [_key(), _key()]
    for key in keys:
        await _defer(session_factory, job_tasks.interval_ai, key=key, lock="document-2")
    await _drain_all(engine)  # the general loop has concurrency 2; the lock still serialises
    (s1, e1), (s2, e2) = [[at for _, _, at in await _events(engine, key)] for key in keys]
    assert e1 <= s2 or e2 <= s1


async def _spans(engine: AsyncEngine, keys: list[str]) -> list[tuple[datetime, datetime]]:
    spans = []
    for key in keys:
        (_, _, start), (_, _, end) = await _events(engine, key)
        spans.append((start, end))
    return sorted(spans)


async def test_other_queues_run_in_parallel_but_ocr_does_not(
    session_factory: Factory, engine: AsyncEngine
) -> None:
    ai_keys, ocr_keys = [_key(), _key()], [_key(), _key()]
    for key in ai_keys:
        await _defer(session_factory, job_tasks.interval_ai, key=key)
    for key in ocr_keys:
        await _defer(session_factory, job_tasks.interval_ocr, key=key)
    await _drain_all(engine)

    (_, first_ai_end), (second_ai_start, _) = await _spans(engine, ai_keys)
    assert second_ai_start < first_ai_end, "ai jobs should overlap (concurrency 2)"
    (_, first_ocr_end), (second_ocr_start, _) = await _spans(engine, ocr_keys)
    assert first_ocr_end <= second_ocr_start, "ocr jobs must not overlap (concurrency 1)"


async def test_retry_until_success(session_factory: Factory, engine: AsyncEngine) -> None:
    key = _key()
    await _defer(session_factory, job_tasks.flaky, key=key)
    await _drain_all(engine)
    assert [(e, a) for e, a, _ in await _events(engine, key)] == [
        ("attempt", 0),
        ("attempt", 1),
        ("attempt", 2),
    ]
    assert await _jobs(engine, "test_flaky") == [("succeeded", 3)]


def test_maintenance_retry_five_attempts_with_exponential_backoff() -> None:
    def wait_after(previous_attempts: int) -> object:
        job: Any = SimpleNamespace(attempts=previous_attempts)
        decision = maintenance.MAINTENANCE_RETRY.get_retry_decision(
            exception=RuntimeError(), job=job
        )
        if decision is None or decision.retry_at is None:
            return None
        return round((decision.retry_at - datetime.now(UTC)).total_seconds())

    assert [wait_after(n) for n in range(5)] == [2, 4, 8, 16, None]


async def test_timeout_aborts_and_retries(session_factory: Factory, engine: AsyncEngine) -> None:
    key = _key()
    await _defer(session_factory, job_tasks.too_slow, key=key)
    started = time.monotonic()
    await _drain_all(engine)
    assert time.monotonic() - started < 4  # two attempts of 0.2 s, not two of 5 s
    assert [e for e, _, _ in await _events(engine, key)] == ["start", "start"]
    assert await _jobs(engine, "test_too_slow") == [("failed", 2)]


async def test_cleanup_auth_state(session_factory: Factory) -> None:
    now = datetime.now(UTC)
    padded = {name: name.ljust(64, "0") for name in ("valid", "idle", "expired")}
    async with session_factory() as db:
        user = User(username=f"cleanup-{_key()}")
        db.add(user)
        await db.flush()

        def session(name: str, *, last_seen: timedelta, expires: timedelta) -> Session:
            return Session(
                id=padded[name],
                user_id=user.id,
                csrf_token_hash="x",
                created_at=now - timedelta(hours=1),
                last_seen_at=now - last_seen,
                expires_at=now + expires,
            )

        stale, locked, fresh = (f"{name}-{_key()}" for name in ("stale", "locked", "fresh"))
        db.add_all(
            [
                session("valid", last_seen=timedelta(minutes=1), expires=timedelta(hours=1)),
                session("idle", last_seen=timedelta(hours=3), expires=timedelta(hours=1)),
                session("expired", last_seen=timedelta(minutes=1), expires=-timedelta(seconds=1)),
                LoginThrottle(key=stale, failures=2, window_started_at=now - timedelta(hours=1)),
                LoginThrottle(
                    key=locked,
                    failures=0,
                    window_started_at=now - timedelta(hours=1),
                    locked_until=now + timedelta(minutes=5),
                ),
                LoginThrottle(key=fresh, failures=1, window_started_at=now),
            ]
        )
        await db.commit()

    await _defer(session_factory, maintenance.cleanup_auth_state, timestamp=0)
    await _drain()
    async with session_factory() as db:
        sessions = set(await db.scalars(select(Session.id).where(Session.user_id == user.id)))
        throttles = set(await db.scalars(select(LoginThrottle.key)))
    assert sessions == {padded["valid"]}
    assert {locked, fresh} <= throttles
    assert stale not in throttles


async def test_remove_old_jobs(session_factory: Factory, engine: AsyncEngine) -> None:
    await _defer(session_factory, job_tasks.record, key=_key())
    await _drain()
    async with engine.begin() as connection:
        # pretend the finished job is older than the retention period
        await connection.execute(
            text(
                "UPDATE procrastinate_events SET at = now() - interval '30 days' WHERE job_id IN "
                "(SELECT id FROM procrastinate_jobs WHERE task_name = 'test_record')"
            )
        )
    await _defer(session_factory, maintenance.remove_old_jobs, timestamp=0)
    await _drain()
    assert await _jobs(engine, "test_record") == []


async def test_cleanup_storage_tmp(session_factory: Factory, data_dir: Path) -> None:
    old, fresh = data_dir / "tmp" / "old.part", data_dir / "tmp" / "fresh.part"
    for path in (old, fresh):
        path.write_bytes(b"partial upload")
    stale = time.time() - maintenance.STALE_TMP_SECONDS - 60
    os.utime(old, (stale, stale))
    await _defer(session_factory, maintenance.cleanup_storage_tmp, timestamp=0)
    await _drain()
    assert not old.exists()
    assert fresh.exists()


async def test_purge_expired_documents_runs(session_factory: Factory, engine: AsyncEngine) -> None:
    await _defer(session_factory, maintenance.purge_expired_documents, timestamp=0)
    await _drain()
    assert [status for status, _ in await _jobs(engine, "purge_expired_documents")] == ["succeeded"]


def _start_worker(
    module: str = "tests.integration.worker_process", *args: str, **extra_env: str
) -> subprocess.Popen[bytes]:
    env = {**os.environ, **extra_env}
    command = [sys.executable, "-m", module, *args]  # fixed modules from this test file
    return subprocess.Popen(command, cwd=BACKEND_DIR, env=env)  # noqa: S603


async def _wait_for(engine: AsyncEngine, key: str, event: str) -> None:
    async with asyncio.timeout(20):
        while event not in [e for e, _, _ in await _events(engine, key)]:  # noqa: ASYNC110 - polls the DB
            await asyncio.sleep(0.2)


async def test_job_survives_worker_crash(
    session_factory: Factory, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _key()
    await _defer(session_factory, job_tasks.slow_idempotent, key=key)
    worker = _start_worker(JOBTEST_SLOW_SECONDS="30")
    try:
        await _wait_for(engine, key, "start")
    finally:
        worker.send_signal(signal.SIGKILL)
        worker.wait(timeout=10)
    assert await _jobs(engine, "test_slow_idempotent") == [("doing", 0)]

    await asyncio.sleep(4)  # the dead worker's heartbeat is now older than 3 s
    monkeypatch.setattr(maintenance, "STALLED_AFTER_SECONDS", 3)
    monkeypatch.setenv("JOBTEST_SLOW_SECONDS", "0")
    await _defer(session_factory, maintenance.recover_stalled_jobs, timestamp=0)
    await _drain_all(engine)
    assert await _jobs(engine, "test_slow_idempotent") == [("succeeded", 2)]
    async with engine.connect() as connection:
        results = await connection.scalar(
            text("SELECT count(*) FROM jobtest.result WHERE key = :k"), {"k": key}
        )
    assert results == 1  # the side effect happened exactly once


async def test_worker_command_stops_gracefully_on_sigterm() -> None:
    worker = _start_worker("digarta.cli", "worker")
    try:
        await asyncio.sleep(3)
        assert worker.poll() is None, "worker should keep running while idle"
        worker.send_signal(signal.SIGTERM)
        assert worker.wait(timeout=15) == 0
    finally:
        if worker.poll() is None:
            worker.kill()
