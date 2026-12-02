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
| REVIEW_REQUIRED | AI_PROCESSING (re-run/chat), APPROVED, DISCARDED |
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
- Retries of the `ai` and `export` stages answer 409 `not_supported_yet` until their jobs exist (M5, M4), so no state is reached without work behind it.
- Each retry counts against the user's upload rate limit, so OCR cannot be kept busy in a loop. Retries are audited (`document.retry`).
- The API reports `attempt` and `retryable`; the UI shows the button only when `retryable` is true.

## Consequences

- Clear, testable behaviour; property-based tests over the transition table.
- More states than the initial list; the UI groups them for users.

## Alternatives considered

- Status flags per step: hard to reason about and to test.
