# ADR-0003: Document state machine and revision-bound approval

- Status: accepted (Product Owner, 2026-11-30)
- Date: 2026-11-30
- Deciders: Product Owner

## Context

Documents pass through ingestion, OCR, AI analysis, review, approval and export. Exports must never be duplicated, and a document is only complete when Paperless-ngx confirms consumption. Approval must refer to exactly what the user saw.

## Decision

States: `RECEIVED`, `OCR_PENDING`, `OCR_PROCESSING`, `READY_FOR_ANALYSIS`, `AI_PROCESSING`, `REVIEW_REQUIRED`, `APPROVED`, `EXPORTING`, `EXPORT_VERIFYING`, `COMPLETED`, plus `FAILED`, `RECONCILING`, `DISCARDED`.

Allowed transitions (main path and exceptions):

| From | To |
|---|---|
| RECEIVED | OCR_PENDING, FAILED, DISCARDED |
| OCR_PENDING | OCR_PROCESSING, DISCARDED |
| OCR_PROCESSING | READY_FOR_ANALYSIS, FAILED |
| READY_FOR_ANALYSIS | AI_PROCESSING, REVIEW_REQUIRED (manual), DISCARDED |
| AI_PROCESSING | REVIEW_REQUIRED, FAILED |
| REVIEW_REQUIRED | AI_PROCESSING (re-run), APPROVED, DISCARDED |
| APPROVED | EXPORTING, REVIEW_REQUIRED (metadata changed) |
| EXPORTING | EXPORT_VERIFYING, RECONCILING (unclear result), FAILED (definitely not uploaded) |
| EXPORT_VERIFYING | COMPLETED, RECONCILING, FAILED |
| RECONCILING | EXPORT_VERIFYING / COMPLETED (found in Paperless), APPROVED (proven absent → re-export allowed), FAILED |
| FAILED | entry state of `failed_stage` (OCR_PENDING, READY_FOR_ANALYSIS, RECONCILING), DISCARDED |

Rules:

- One pure transition function validates every change; persistence uses optimistic locking (`version` column).
- `FAILED` stores `failed_stage`, `error_code`, `attempt`. An export retry always goes through `RECONCILING`.
- Every metadata change creates an immutable revision. An approval stores document SHA-256, revision ID, user and timestamp. Export uses exactly the approved revision; any later change invalidates the approval.
- Reconciliation checks the Paperless task ID and the document checksum in Paperless-ngx before any new upload.

## Implementation (2026-12-02, #20)

- **Pure function and service:**
  - `digarta.documents.state.transition()` holds the table above and is the only validation.
  - `digarta.documents.service.change_state()` is the only writer of `documents.state`.
  - The `version` column makes concurrent changes fail with `StaleDataError` instead of overwriting.
- **Stages and retries:** the stages are `ocr`, `ai` and `export`.
  - `FAILED` stores `failed_stage` (the stage of the state that failed), `error_code` and an `attempt` counter. A CHECK constraint keeps them present exactly while the document is `FAILED`.
  - A retry may only go to the entry state of the stored stage (`OCR_PENDING`, `READY_FOR_ANALYSIS`, `RECONCILING`) or to `DISCARDED`.
- **Error codes:** `original_modified`, `processing_failed`, `processing_timeout`, `processing_interrupted`. The UI shows a translated text for each; they never contain document content.
- **`RECEIVED` is transient:** an upload inserts the document and moves it to `OCR_PENDING` in the same transaction that enqueues its processing job.
- **Processing job:** `process_document` (queue `ocr`) uses a queueing lock `process:<id>` and a lock `document:<id>`. It is idempotent: it continues from `OCR_PROCESSING` after a crash and does nothing in any other state.
  - Up to 3 attempts, 15 minutes each. After the last attempt the job sets `FAILED` itself.
  - In #20 the step only verifies the original's hash; #21 and #22 add the actual processing there.
- **Reconciler:** `reconcile_documents` runs at worker start and every 5 minutes.
  - It re-enqueues `OCR_PENDING` documents without a job.
  - It fails `OCR_PROCESSING` documents without a job after 20 minutes with `processing_interrupted`.
- **Tests:** the table is compared with this ADR, and property-based tests (Hypothesis) cover random walks. A worker SIGKILL test shows that nothing is lost and nothing is processed twice.

## Retry by the user (2026-12-02, #24)

- `POST /api/v1/documents/{id}/retry` (owner, session and CSRF) moves a `FAILED` document to the entry state of its stage through the same transition function. For the `ocr` stage, the processing job is enqueued in the same transaction. `attempt` is kept and grows with the next failure.
- **Retryable codes:** `processing_failed`, `processing_timeout`, `processing_interrupted`, `processing_resource_limit` and `too_many_pages`; the last two can succeed after an admin raised the limits.
- **Not retryable:** errors caused by the file itself (`original_modified`, `pdf_encrypted`, `pdf_invalid`, `email_invalid`, `email_too_complex`). They answer 409 `not_retryable`.
- Since #32 every stage is retryable: an `ai` failure returns to READY_FOR_ANALYSIS, where the user starts a new suggestion or edits by hand. Since #29, export failures (except `original_modified`) are retryable; they go through RECONCILING and the export job (ADR-0007).
- Each retry counts against the user's upload rate limit, so OCR cannot be kept busy in a loop. Retries are audited (`document.retry`).
- The API reports `attempt` and `retryable`; the UI shows the button only when `retryable` is true.

## Revisions and approval (2026-12-02, #28)

- **Revisions:** `POST /api/v1/documents/{id}/revisions` stores the metadata the user edited as the next immutable revision (`document_revisions`: number, Paperless-ngx instance, validated content, source, author, time).
  - The content mirrors `post_document` of Paperless-ngx: title, date, correspondent, document type, tags, archive serial number and custom field values.
  - Every ID must be in the metadata cache of the user's own connection to the chosen instance (ADR-0011), and custom field values are checked per data type. Field errors answer 422 with the field path.
  - The client sends the revision it edited (`base_revision`); a newer one answers 409 `revision_outdated`. Content equal to the current revision creates nothing (200).
  - READY_FOR_ANALYSIS and APPROVED move to REVIEW_REQUIRED. At most 500 revisions per document.
- **Approval:** `POST …/approval` with the revision number moves REVIEW_REQUIRED to APPROVED for exactly the current revision.
  - The IDs are validated again (`metadata_changed`), and the original is hashed again (`original_modified`).
  - `document_approvals` stores the document SHA-256, revision, user and time.
- **Invalidation:** a new revision invalidates the approval (`changed`), and `DELETE …/approval` withdraws it (`revoked`); both return to REVIEW_REQUIRED. The approval row is kept with `invalidated_at`.
- **Append-only:** database triggers refuse UPDATE and DELETE on revisions. Approvals may only be invalidated once. Rows disappear only through the cascade when their document is deleted (`pg_trigger_depth() > 1`).
- **Concurrency:** the document row is locked (`FOR NO KEY UPDATE`) for each change, and the optimistic `version` and the unique revision number turn races into 409 `conflict`.
- **Read models:** `documents.revision_count`, `approved_revision` and `approved_at` mirror the tables for lists and the export (#29).
- **Audit:** `document.revision.create`, `document.approve` and `document.approval.invalidate` with revision numbers only, never metadata content.

## Consequences

- Clear, testable behaviour; property-based tests over the transition table.
- More states than the initial list; the UI groups them for users.

## Alternatives considered

- Status flags per step: hard to reason about and to test.

## Chat (2026-12-03, #35)

The metadata chat (FR-35) does **not** change the document's state. Its answers are proposals; applying one is a revision save (source `chat`) through the same rules as a manual save. So a chat neither moves a document to AI_PROCESSING nor approves or exports it.

## Review aids (2026-12-03, #36)

The approval dialog lists the values to be transferred and what differs from the latest AI or chat result (or says that the AI result is taken over unchanged). The revision history shows each revision's changes against the previous one. The whole flow up to the transfer is covered by the end-to-end test (TESTING.md).
