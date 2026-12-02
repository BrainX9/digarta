# ADR-0002: PostgreSQL-based job queue (Procrastinate) instead of Celery and Valkey

- Status: accepted (Product Owner, 2026-11-30; library verification in #3)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

The target stack listed Celery with Valkey. Requirements: persistent job state, retries, timeouts, idempotency, configurable concurrency and recovery after restarts. The Product Owner requires as few containers as possible. Celery 5.6 has no native Valkey support; Valkey works only through the Redis transport. Document state must live in PostgreSQL anyway.

## Decision

Use Procrastinate (PostgreSQL-backed task queue) as the job queue. Jobs are enqueued in the same database transaction as the document state change. Queues: `ocr` (concurrency 1 by default), `ai`, `export`, `maintenance`. Idempotency combines Procrastinate locks/queueing locks with state checks in each task. A reconciler job runs at worker start and periodically to recover stalled work and unclear exports.

## Consequences

- One container fewer (no Valkey), one state store, atomic "state change + enqueue".
- Smaller ecosystem than Celery; monitoring via own UI/queries.
- Slight additional database load (negligible at expected volume).
- M1 must verify: current version, licence, maintenance status, compatibility with psycopg 3, SQLAlchemy and Alembic (schema managed through migrations).

## Verification (2026-11-30, #3)

Procrastinate 3.12.0 passed the verification with psycopg 3.3.9, SQLAlchemy 2.1.9 (async), Alembic 1.20.1 and PostgreSQL 18:

- The schema is applied through Procrastinate's bundled Alembic revisions.
- Jobs are enqueued in the SQLAlchemy transaction.
- `queueing_lock` prevents duplicate jobs.
- Retries work.
- Jobs of a killed worker are recovered as stalled jobs.

Implementation consequences: delivery is at least once, so tasks must be idempotent. Hard timeouts are implemented by the tasks. Procrastinate revisions cannot be downgraded. Details are in [docs/licensing.md](../licensing.md#verification-results).

## Implementation (2026-12-01, #9)

- **Schema:** Procrastinate's bundled Alembic revisions (`version_locations`) are joined to the app history by merge revision `0003`, so there is a single head. They cannot be downgraded. After Procrastinate upgrades that bring new revisions, a new merge revision is needed (guarded by a test).
- **Worker:** `digarta worker` runs two loops in one process: `ocr` with concurrency 1, and `ai`/`export`/`maintenance` with configurable concurrency. Both stop together on SIGTERM/SIGINT. The workers use LISTEN/NOTIFY, with polling every 30 s and a heartbeat every 10 s as a safety net.
- **Atomic enqueue:** `defer_in_transaction()` uses the SQLAlchemy session's connection.
- **Recovery:** the periodic `recover_stalled_jobs` re-queues jobs of workers without a heartbeat for 60 s. The SIGKILL test shows the job completes and its side effect happens exactly once.
- **Maintenance:** sessions and throttling clean-up; finished jobs are removed after the retention period.
- **Retries:** `RetryStrategy.max_attempts` counts retries, not attempts.

## Document reconciler (2026-12-02, #20)

`recover_stalled_jobs` re-queues jobs of dead workers. `reconcile_documents` covers what is left: documents whose job was deleted, failed for good or never enqueued. It runs once at worker start (enqueued with a queueing lock) and every 5 minutes. The rules are described in ADR-0003.

## Alternatives considered

- Celery + Valkey (Redis transport): mature, but an extra container and a second state store requiring an outbox pattern. Remains the documented fallback.
- Other PostgreSQL queues (e.g. PgQueuer): evaluated in M1 only if Procrastinate fails verification.
