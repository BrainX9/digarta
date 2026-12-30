# ADR-0025: Invoice document view and the invoice field

- Status: accepted (0.10.0)
- Date: 2026-12-30
- Version: 0.10.0

## Context

Version 0.10.0 has two topics for the invoice area (ADR-0013):

1. Users open an invoice to check and edit its payment details, but had to open Paperless-ngx in another tab to see the document itself.
2. Invoices were recognised by document type only. The PO also marks payment requests with a Paperless-ngx boolean custom field (named "Zahlungsaufforderung" on the PO's instance; the name must not be built in).

## Decision

### 1. The document next to the invoice

- `GET /api/v1/invoices/{instance_id}/{paperless_id}/document` returns the document as PDF. DIGARTA fetches Paperless-ngx `GET /api/documents/{id}/preview/` (the archived PDF, or the original if there is none) with the **user's own token** through the outbound client (SSRF protection, no redirects).
- **Access** is the one of the invoice editor (ADR-0017 §2): the user's own connection, and the document must be in the user's own cache. A document the user only transferred, a foreign document, or the same ID on another instance is 404. Paperless-ngx checks the user's rights again with that token. No API keys, no token ever reaches the browser.
- **Privacy:** the PDF passes through DIGARTA in memory only. It is not stored, not cached (`Cache-Control: private, no-store`), never sent to an AI provider, and privacy classes (ADR-0014) are not involved, because nothing is processed. The existing admin setting for previews (`task_preview`, ADR-0017 §6) applies here too: with `link`, the endpoint answers 404 and the page shows only "Open in Paperless-ngx". The invoice detail (`GET …/{paperless_id}`) says which mode applies in the new field `preview`.
- **Format:** only PDF is passed on (judged by its first bytes, served as `application/pdf` whatever Paperless-ngx says, `attachment`, `nosniff`, sandbox CSP). Anything else is 415 `unsupported_format`; the page then explains it and links to Paperless-ngx. At most 64 MB, larger documents are opened in Paperless-ngx.
- **UI:** the existing PDF.js preview (`PdfPreview`: every page, zoom, page count, lazy rendering, fallback decoders from 0.8.0) is reused with a URL, plus an optional full-screen button (Fullscreen API, only where the browser supports it). The invoice page uses the wide layout of 0.9.0: from 1280 px form and document stand side by side (the document stays in view while scrolling), below that the document follows the form. The document is loaded once per page view; saving or reloading the invoice does not load it again. A failed load (404, 409, 415, network) shows a message in the document card; the invoice stays editable.
- **Local documents:** invoices are Paperless-ngx documents (ADR-0013 §5), so the document always comes from Paperless-ngx, also for documents DIGARTA transferred (their local copy may already be gone after the retention period).

### 2. The invoice field

- **A seventh field role `invoice`** (boolean) in the invoice settings per instance, stored by its Paperless-ngx field ID in `invoice_settings.invoice_field_id` (migration 0035, `NULL` for existing instances). It is chosen like the task field (ADR-0015), but never created by DIGARTA: the name is the admin's own (the PO uses "Zahlungsaufforderung"), so no name is built in. A request to create it is refused with `not_creatable`.
- **Rule:** a document is an invoice if its document type is one of the chosen invoice types **OR** its invoice field is `true` (the recommendation of the 0.10.0 order). `false`, an empty value, a missing field, a text "true" or no field configured never count. "Open only" applies to invoices found either way.
- **Possible configurations:** types only (exactly as before 0.10.0, also after the upgrade), field only (no types chosen), or both.
- **Sync:** one more Paperless-ngx query, `custom_field_query=[field,"exact",true]`, combined with the open condition as `["AND",[[field,"exact",true],["OR",[…open…]]]]` (verified against Paperless-ngx 3.5.1). Types, invoice field and tasks are separate queries; a document found by several is one cache row (the existing de-duplication by Paperless ID), so it is listed, summed and selected once.
- **Validation:** the chosen ID must be a boolean field in the admin's own metadata cache (`wrong_field` otherwise, which also covers typed-in or foreign IDs), and it must not be the Paid or Task field (`same_field`).
- **Renamed, deleted or retyped fields:** a renamed field keeps its ID, so nothing changes. If the field is no longer a boolean in a user's metadata cache (deleted, retyped, or not visible to that user's token), the sync leaves the field query out and logs a warning; invoices are then found by type only, and the sync does not fail (Paperless-ngx refuses queries with unknown fields). The admin settings show `field_problems` (`missing`, `wrong_type`) for every mapped field.
- **Changes in Paperless-ngx:** the next sync replaces the cache. A document set to "no" disappears from the list; its payment fields stay in Paperless-ngx, where they always were (DIGARTA never writes because of a sync). Paperless-ngx unreachable: the old cache stays, as before.
- **Elsewhere:** the task list shows open field invoices like open type invoices, and the task detail view's "is invoice" follows the same rule. In the invoice editor, the field appears among the invoice fields under its own name.

## Consequences

- Each opened invoice loads its PDF once from Paperless-ngx; nothing is kept in DIGARTA.
- Admins who do not want documents to pass through DIGARTA keep `link` and get only the link, as for tasks.
- Documents larger than 64 MB, and documents without a PDF, are shown in Paperless-ngx only.
- Invoices can be marked per document in Paperless-ngx, independent of their type. One more query per sync and connection when the field is configured.
- A new invoice field is used by a user's sync only after that user's metadata cache knows it (periodic refresh, or "Save and check" on the Paperless page).
