# ADR-0007: Paperless-ngx export, task tracking and reconciliation

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

Paperless-ngx accepts uploads asynchronously: the upload endpoint returns a task ID; consumption may succeed, fail or be rejected as a duplicate later. Duplicate transfers must be prevented.

## Decision

1. Export runs only for an approved revision and records an export attempt before the upload.
2. Upload via `POST /api/documents/post_document/` with the metadata the endpoint supports; store the returned task UUID immediately.
3. Poll `/api/tasks/?task_id=<uuid>` (with backoff and timeout) until success with a document ID, or failure.
4. Apply remaining metadata (e.g. custom fields, if not supported at upload in the target version) via `PATCH /api/documents/<id>/`.
5. Only then mark the document `COMPLETED`.
6. On any unclear outcome (timeout, lost response, worker crash) go to `RECONCILING`: look up the task ID and search Paperless-ngx by document checksum before any new upload. A Paperless "duplicate" failure is treated as a reconciliation case.
7. The supported Paperless-ngx API version and minimum release are defined in M4 and verified against `/api/schema/`.

## Consequences

- Robust against crashes and network errors; exactly-once effect from the user's perspective.
- Requires an integration test environment with Paperless-ngx (Testcontainers) in M4.

## Alternatives considered

- Consume folder: no task feedback, no reliable status tracking.
