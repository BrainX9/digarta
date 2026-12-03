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

## Implementation (2026-12-03, #29)

- **Start:** the owner clicks "Transfer to Paperless-ngx" on an approved document (`POST /api/v1/documents/{id}/export`): APPROVED → EXPORTING, with the job enqueued in the same transaction. Approval and transfer are separate steps (PO decision).
- **Job `export_document`** (queue `export`, lock `document:<id>`, idempotent). It schedules its next step itself (10 s at first, up to 10 min):
  - EXPORTING: the file is hashed against the approval's SHA-256. The attempt (`document_exports`, status `uploading`) is committed **before** `POST /api/documents/post_document/` sends exactly the approved revision (title, created, correspondent, document type, tags, ASN, custom fields as an ID→value map; no PATCH needed).
    - An attempt already in `uploading` means an earlier run stopped mid-upload: RECONCILING, never a second upload.
    - E-mails upload their body PDF; the attempt stores the SHA-256 of the file actually sent.
  - **Upload outcomes:** a task UUID → EXPORT_VERIFYING. A 4xx answer, or a connection that never got through (blocked, unresolvable, unreachable, TLS), is definitely not stored → FAILED (`paperless_rejected`, `paperless_unavailable`). A timeout, a 5xx, a lost connection or a broken answer after sending is unclear → RECONCILING.
  - EXPORT_VERIFYING: `GET /api/tasks/?task_id=`. `success` → COMPLETED (`created`). `failure` with `duplicate_of` → COMPLETED (`already_present`; the existing Paperless-ngx document stays unchanged, PO decision). Other failures → FAILED `paperless_consumption_failed`. A task not listed after 15 min → RECONCILING; no result after 24 h → FAILED `export_stalled`.
  - RECONCILING: check the known task, else search `GET /api/documents/?checksum__iexact=` (Paperless-ngx 3.x stores the SHA-256 of the original). Found → COMPLETED (`found_by_checksum`). Not found and definitely not stored, or 15 min after the attempt → APPROVED, so a new upload is allowed.
- **Recovery:** `reconcile_documents` (every 5 min) re-enqueues the job for export states without a job. A FAILED export is retried through RECONCILING (ADR-0003); every export error except `original_modified` is retryable.
- **Duplicates in Paperless-ngx 3.x:** by default Paperless-ngx stores a duplicate again and only logs a warning; it rejects duplicates (`duplicate_of`) only with `PAPERLESS_CONSUMER_DELETE_DUPLICATES=true`. DIGARTA follows the instance's setting: `created` in the first case, `already_present` in the second. DIGARTA itself never uploads a document twice.
- **Minimum version:** Paperless-ngx 3.0, API version 10 (ADR-0011). Verified against Paperless-ngx 3.5.1 in Testcontainers (`tests/paperless`, CI job "Paperless-ngx integration").

## Consequences

- Robust against crashes and network errors; exactly-once effect from the user's perspective.
- Requires an integration test environment with Paperless-ngx (Testcontainers) in M4.

## Alternatives considered

- Consume folder: no task feedback, no reliable status tracking.
