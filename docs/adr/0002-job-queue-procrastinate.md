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

## Alternatives considered

- Celery + Valkey (Redis transport): mature, but an extra container and a second state store requiring an outbox pattern. Remains the documented fallback.
- Other PostgreSQL queues (e.g. PgQueuer): evaluated in M1 only if Procrastinate fails verification.
