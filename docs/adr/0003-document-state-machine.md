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

## Consequences

- Clear, testable behaviour; property-based tests over the transition table.
- More states than the initial list; the UI groups them for users.

## Alternatives considered

- Status flags per step: hard to reason about and to test.
