# ADR-0002: PostgreSQL-based job queue (Procrastinate) instead of Celery and Valkey

- Status: proposed (option chosen by the Product Owner on 2026-11-30; library verification pending in M1)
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

## Alternatives considered

- Celery + Valkey (Redis transport): mature, but an extra container and a second state store requiring an outbox pattern. Remains the documented fallback.
- Other PostgreSQL queues (e.g. PgQueuer): evaluated in M1 only if Procrastinate fails verification.
