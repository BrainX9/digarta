# ADR-0010: E-mail and attachment handling

- Status: accepted (Product Owner, 2026-12-02)
- Date: 2026-12-02
- Deciders: Product Owner

## Context

Users upload e-mails (`.eml`, FR-11) as well as PDFs. An e-mail usually has a body and often one or more attachments, for example an invoice PDF. Paperless-ngx expects one file per document, and the review flow (ADR-0003) works on one document at a time. FR-14 left open how an e-mail maps to documents (#18).

## Decision

- **The mail body always becomes its own document.** The plain-text part is preferred. Otherwise the HTML part is sanitised and converted to text. Remote content is never fetched, and scripts are never kept. The body is rendered as a PDF, so it can be reviewed, approved and transferred like any other document. The header fields From, To, Date and Subject are shown at the top.
- **Each PDF attachment is listed as a selectable attachment.** The user decides per attachment whether it becomes a separate document. A selected attachment becomes a child document: it gets its own state machine, revisions, approval and export, and refers to the e-mail document as its parent.
- PDF attachments of nested, forwarded messages (`message/rfc822`) are listed as well.
- Other attachment types (images, Word and so on) are listed as "not supported yet" and are not processed until #45 (M8).
- The original `.eml` stays the write-once original of the e-mail document (#16). Selected attachments are written as originals of their child documents, with their own SHA-256. Duplicate detection (FR-13) therefore also applies to attachments.
- Limits apply to keep the parsing of untrusted e-mails bounded: the number of MIME parts, the nesting depth and the decoded size per attachment (the upload limit). They are enforced in the worker during processing (#22), not during upload.

## Implementation (2026-12-02, #22)

- **Parsing in the sandbox:** messages are parsed with the standard library (`email`, `policy.default`) inside the sandbox subprocess of ADR-0006.
  - Limits: 200 MIME parts and depth 10. Each decoded attachment may be at most the upload limit, all together at most four times that.
  - Exceeding a limit gives `email_too_complex`; an unreadable message gives `email_invalid`.
- **Body text:** `text/plain` is preferred. HTML is converted to plain text with a stdlib `html.parser` subclass that keeps only text and line structure. Script, style, head, title, template and noscript content is dropped; attributes, links and images never survive, and nothing is fetched.
- **Body PDF:** fpdf2 with DejaVu Sans (`DIGARTA_BODY_FONT`), stored as the derived file `body.pdf`. Its text is extracted per page without OCR. Forwarded messages are appended as quoted sections with their own headers.
- **Attachments:**
  - Every attachment is listed in `email_attachments`: position, display name, type, size, SHA-256, whether it is supported, and the child document.
  - PDF attachments, recognised by content, are stored as derived files `attachment-<n>.pdf`.
  - The owner takes one over through `POST /api/v1/documents/{id}/attachments/{n}/import`. The copy becomes the write-once original of a new document with `parent_id` and source `email`; its SHA-256 is re-checked, and processing is enqueued in the same transaction.
  - Duplicates and repeated take-overs answer 409.
  - Reprocessing an e-mail keeps the links to child documents that were already taken over.
- **Data model:** `documents.parent_id` is `RESTRICT`, so an e-mail with child documents cannot be deleted silently. Retention (#40) has to delete children first.

## Consequences

- `documents` gets a nullable `parent_id`, with the same owner as the parent, and the queue shows attachments below their e-mail. #22 adds both.
- Generating the body PDF needs a PDF library. It is chosen in #22 and must be licence-compatible (AGPL-3.0) and need no external renderer or network access.
- Deleting or discarding an e-mail document does not silently delete child documents that were already approved or transferred. The retention rules (FR-54) apply to each document separately.

## Alternatives considered

- Only the attachments become documents and the body is used as context: no record of e-mails without attachments, and less transparency.
- Every part becomes a document automatically: this creates unwanted documents, such as signatures, logos and newsletters, which users would have to discard.
- Passing the `.eml` unchanged to Paperless-ngx: this needs Tika/Gotenberg in Paperless, and the user could not review the attachments separately.
