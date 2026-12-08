# ADR-0022: Upload contract: 201, duplicates as success, no echoed values

- Status: accepted (0.8.0 sprint 1)
- Date: 2026-12-08
- Version: 0.8.0

## Context

Scan apps such as ScanPush reported "delivery unconfirmed" after uploads to `POST /api/v1/documents/upload` and warned that a retry could create a duplicate:

- DIGARTA answered **202 Accepted**, which HTTP defines as "accepted, not yet done". Many upload clients only treat 200 and 201 as a confirmed delivery.
- A repeated upload of the same file answered **409 Conflict**, which clients show as a failure although the file is in DIGARTA.

Two related problems surfaced while analysing the contract:

- **Echoed secrets:** FastAPI's default 422 answer echoes every rejected value (`input`), so an AI provider key that was too long came back in plain text.
- **Keys cut short:** provider keys were limited to 512 characters and the input field cut longer pasted keys without notice, so tokens of about 800 characters (IONOS) never worked.

## Decision

Decided by the Product Owner on 2026-12-08.

1. **New upload: 201 Created** with `Location: /api/v1/documents/{id}`. When DIGARTA answers, the original is written and synced to disk, and the document row and its processing job are committed in one transaction (ADR-0002); a failure before that is never confirmed.
2. **Same file again: 200 OK** with the existing document and `duplicate: true`. No new document, no new job; rules, automations and transfers do not run again, and the stored privacy class and metadata stay as they are. Duplicates are detected per user (unique index on owner and SHA-256, safe against parallel uploads). Another user's identical file is a new document, so the answer reveals nothing about other users.
3. **Purged documents are no duplicates:** the unique index is partial (`WHERE purged_at IS NULL`, migration 0032), so a file can be uploaded again after the retention purge.
4. **Body:** the earlier fields stay (`id`, `state`, `kind`, `filename`, `size_bytes`, `sha256`, `created_at`). New fields:
   - `duplicate`;
   - `privacy_class`;
   - `document_url`, the web UI page, built from the request; behind a proxy only from `X-Forwarded-Proto`/`-Host` of `DIGARTA_TRUSTED_PROXIES`, and `null` if the host is not a plain name or address.

   201 and 200 confirm the delivery only; `state` shows the processing, and OCR, AI and the transfer are separate steps.
5. **Errors stay:** 400, 401/403, 413, 415, 429 (`Retry-After`) and 507. There is no compatibility mode for 202/409; the change is documented as a breaking change.
6. **Validation errors (422)** of every endpoint carry location, type, message and limits only, never the submitted value (`digarta.api.errors`).
7. **Provider keys** may have up to 4096 characters. Longer input is refused visibly; input fields no longer use `maxLength`, so pasted keys are never cut. The Paperless-ngx token stays limited to 256 characters (tokens have 40), also without silent cutting.

## Consequences

- Upload clients can treat 200 and 201 as "delivered" and retry safely after timeouts or lost connections.
- Scripts that expect exactly 202 or 409 must be adapted; Apple Shortcuts following the guide keep working.
- Keys that were cut before cannot be recovered and must be entered again.
