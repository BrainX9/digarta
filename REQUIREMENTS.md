# Requirements

Status: draft for version 1.0. Items marked **(open)** depend on a pending Product Owner decision (see [ROADMAP.md](ROADMAP.md#open-decisions)).

## 1. Goal

Prepare documents for Paperless-ngx quickly and under control: less manual metadata entry, with a human check before every transfer.

## 2. Roles

| Role | Capabilities |
|---|---|
| **User** | Own queue, own uploads, own API keys, own Paperless connection token **(open)**, select allowed AI models, review, approve, export. |
| **Admin** | User management, system configuration, AI provider management, Paperless instance configuration, enable/disable external AI providers, audit log. Admins have **no automatic access** to other users' documents. |

## 3. Functional requirements

### Accounts and authentication
- **FR-01** Local user accounts with secure password hashing.
- **FR-02** Session-based web authentication with CSRF protection.
- **FR-03** Roles `user` and `admin`.
- **FR-04** Authentication layer prepared for OpenID Connect; Synology SSO later.
- **FR-05** Personal, revocable API keys (shown once on creation, stored hashed, scope `upload`).

### Document ingestion
- **FR-10** Upload of PDF and EML files via the web UI. **(implemented 2026-12-02, #15)** Drag and drop or file selection on the documents page; files are uploaded one after another with progress and a clear reason for every rejection.
- **FR-11** Upload via REST API: `POST /api/v1/documents/upload`, authenticated with a personal Bearer API key or a web session. Suitable for Apple Shortcuts. **(implemented 2026-12-02, #14)** `multipart/form-data` with one field `file`; the type is detected from the content (PDF or e-mail); limit 100 MB and 60 uploads per 10 minutes per user (configurable); answers 202 with the new document, whose processing is already queued (state `OCR_PENDING` since #20).
- **FR-12** Each document belongs to exactly one user and appears in that user's personal queue. **(implemented, #15)** `GET /api/v1/documents` (newest first, keyset pagination) and `GET /api/v1/documents/{id}` return only the signed-in user's documents; admins included, foreign IDs answer 404 like unknown ones.
- **FR-13** Duplicate uploads by the same user are detected (content hash) and reported. **(implemented, #14)** 409 with the ID of the existing document; the same file uploaded by another user is not a duplicate, so uploads reveal nothing about other users.
- **FR-14** EML handling **(decided 2026-12-02, #18, ADR-0010)**: the mail body always becomes its own document (rendered as PDF with the header fields at the top). Each PDF attachment, including those of forwarded messages, is listed and can be selected as a separate child document. Other attachment types are ignored until M8 (#45).

### Processing
- **FR-20** Local text extraction; existing text layers are reused per page, OCR (German and English) only where needed. Mixed PDFs are supported.
- **FR-21** Original files remain unchanged; processing results are stored separately.
- **FR-22** Extracted text is stored per page with its source (native/OCR).
- **FR-23** Integrated document preview. **(implemented 2026-12-02, #23)** Document page with a PDF.js preview (OCR version for PDFs, body PDF for e-mails) and the extracted text per page; owner only.

### AI suggestions
- **FR-30** Per-document selection of an AI model from the models an admin has enabled. Admins manage providers, models and their API keys centrally; every user may use every enabled model (decided in #30, ADR-0008).
- **FR-31** Support for local (e.g. Ollama) and external OpenAI-compatible providers; native adapters where required (implemented in #31: Ollama and OpenAI-compatible adapters behind one interface, ADR-0008).
- **FR-32** Local and external providers are clearly labelled in the UI; external providers can be disabled globally by an admin (implemented in #33: kill switch effective before every call, `ai.call` audit without content).
- **FR-33** Suggestions for title, document date, correspondent, document type, tags and custom fields, restricted to metadata that exists in Paperless-ngx (creating new entries only with explicit user action). Implemented in #32 (ADR-0008): suggestions become a revision with source `ai`.
- **FR-34** AI output is validated against a schema and against known IDs; invalid parts are discarded and reported (implemented in #32: per-part validation with a report on the revision).
- **FR-35** Chat-based refinement of suggestions with streaming responses (implemented in #35: answers are proposals that become a revision only through "Apply"; the chat never changes the state, approves or exports; history per document, owner only).

### Paperless-ngx integration
- **FR-40** Retrieve existing correspondents, document types, tags and custom fields from Paperless-ngx (cached, refreshable); cached per connection, refreshed automatically and on request (#27, ADR-0011).
- **FR-41** Data model supports multiple Paperless-ngx instances. Admins configure the instances; every user stores their own API token per instance, so exports belong to that user and respect their Paperless-ngx permissions (decided in #25, ADR-0011; implemented in #26 for Paperless-ngx 3.0 or newer).
- **FR-42** Manual editing of all metadata (implemented in #28: title, date, correspondent, document type, tags, ASN and custom fields, validated against the user's Paperless-ngx metadata; every save creates an immutable revision).
- **FR-43** Explicit user approval before every transfer, bound to the exact document and metadata revision. Any change after approval invalidates it. Implemented in #28 (ADR-0003); since #36 the approval dialog shows what differs from the latest AI result, and the history shows each revision's changes.
- **FR-44** Transfer to Paperless-ngx and monitoring of the consumption task until Paperless-ngx confirms success (implemented in #29, ADR-0007).
- **FR-45** No duplicate transfers. If the export state is unclear, a reconciliation with Paperless-ngx happens before any new upload attempt (implemented in #29: by task and by SHA-256 checksum).

### Operations
- **FR-50** Admin system configuration (providers, Paperless instances, limits, retention).
- **FR-51** Error handling and retry of failed processing steps from the correct stage. **(implemented for document processing 2026-12-02, #24)** "Try again" on the document page and in the list returns a failed document to the entry state of its stage and enqueues the job. It is offered only for errors another attempt can overcome, and it counts against the upload rate limit. AI and export retries follow with M5 and M4.
- **FR-52** Audit log for security-relevant actions (logins, key changes, approvals, exports, external AI calls, admin changes).
- **FR-53** Docker-based operation on a Synology NAS.
- **FR-54** Retention and deletion of originals, extracted text and chat history **(decided 2026-12-02, #19)**:
  - Content is deleted **30 days** after a document reaches `COMPLETED` (Paperless-ngx confirmed the transfer) or `DISCARDED`. The period is configurable by an admin from 0 to 365 days; until admin settings exist (FR-50), it is set with an environment variable.
  - Deleted content: the original file, derived files, extracted text, chat history and AI suggestions, and the content of metadata revisions, including the original file name.
  - Kept: a minimal record (document ID, owner, SHA-256, kind, size, state, timestamps, Paperless-ngx document ID). Duplicate detection (FR-13) and traceability therefore keep working, and the audit log is unaffected.
  - Documents that are not finished (any other state, including `FAILED`) are never deleted automatically; the user can discard them.
  - Implemented in #40: the hourly job `purge_expired_documents`, period `DIGARTA_RETENTION_DAYS` (default 30, 0–365). Revisions, approvals (with their export attempts), text, chat and e-mail attachment rows are deleted; the document page then says so. The audit log is append-only and is not deleted automatically.
- **FR-56** Users delete their own documents in DIGARTA (0.2.0): `DELETE /api/v1/documents/{id}` and a button with confirmation in the list and on the document page. The row and everything belonging to it (files, text, revisions, approvals, chat, attachment rows) are removed completely, so the same file can be uploaded again; e-mail child documents stay. Not while a transfer runs (`EXPORTING`, `EXPORT_VERIFYING`, `RECONCILING`); during OCR or an AI suggestion the jobs stop quietly. Paperless-ngx is never contacted. Owner only (others and admins get 404); API keys need the new scope `delete`. Audited as `document.delete` without content or file name.
- **FR-57** Invoices (0.2.0, ADR-0013): admins configure per Paperless-ngx instance the invoice document types, whether only open invoices are fetched, and the custom fields Paid, Payment method, Amount and Paid on (existing or created through the Paperless-ngx API).
- **FR-58** Page "Rechnungen": invoices from the user's own connections, cached and synced (button and periodically), filtered by correspondent, document type, paid/open, due state and instance (instance only with more than one). Since 0.3.0: server-side paging (25/50/100) and the sum of the open filtered invoices per currency, with the count of open invoices without an amount.
- **FR-61** Bulk paid status (0.4.0, ADR-0013): select single invoices, the current page or all filtered invoices (with exclusions), confirm, and mark them paid or open in Paperless-ngx with a per-invoice result and retry of failures.
- **FR-62** Adjustable invoice list (0.4.0, ADR-0013): each user chooses and orders the visible invoice columns (title mandatory), stored on the server, with a way back to the default.
- **FR-63** Privacy classes (0.5.0, ADR-0014): documents and AI model connections have class 1 (green, strict), 2 (orange) or 3 (red). A model gets document data only if `model_class <= document_class`, checked on the server right before every transfer. New uploads get the admin's default class (1); unclassified models get nothing; the owner can change a document's class (lowering only with confirmation).
- **FR-64** Model picker (0.5.0): one picker for suggestion and chat, grouped by class; models not allowed for the document are visible, greyed out and not selectable, with the reason; without any allowed model an explanation appears.
- **FR-75** Titles and chat (0.8.0, ADR-0024): the AI title replaces the current title only for generic file names (scanner, scan app, camera, timestamps) or titles from the AI or rules; meaningful file names and titles set by the user, the chat or Paperless-ngx stay, and the AI title is offered as an alternative. The chat shows messages as speech bubbles in a scrolling history, and each proposal as a card with status (open, applied, rejected), a table "field | before | new" and the actions apply and reject; a rejected proposal can no longer be applied.
- **FR-74** OCR models (0.8.0, ADR-0023): admins mark models of the AI providers with image input (OpenAI-compatible, e.g. LM Studio or a host, or Ollama) for text recognition, with a connection test on a synthetic image. Users let such a model recognise the pages of a PDF without a text layer, or all pages; automations can do it before the suggestion (condition "pages without a text layer", action "OCR with model X", needs "automation allowed"). The privacy class is checked before every page; refused models receive nothing. The recognised text takes precedence over Tesseract or native text, which stays unchanged, and the original file is never changed. No extra container.
- **FR-73** Upload confirmation and long keys (0.8.0, ADR-0022): a new upload answers 201 with `Location`; the same file again answers 200 with the existing document and `duplicate: true`, without a new document or job. The answer carries `privacy_class` and a link to the document page. Purged documents are no duplicates. Validation errors never echo submitted values. AI provider keys of up to 4096 characters are stored and sent unchanged; longer keys are refused visibly, never cut.
- **FR-72** Task history and status filter (0.7.0, ADR-0021): the task list filters by status (open by default, done, all) on the server with the existing filters, sorting and paging. DIGARTA records per user and instance when a task was marked, edited (field names only), had its due date changed, was done or reopened in DIGARTA, or was marked as done in Paperless-ngx (seen by a complete sync); failed attempts are recorded and never close a task. The task detail view shows this history. Paperless-ngx stays the truth for "open". Existing tasks and completions from the audit log are taken over without invented times.
- **FR-71** Automatic processing and default tag (0.7.0, ADR-0019, ADR-0020): after text recognition a waiting automation evaluates content conditions, sets the final privacy class and starts the configured suggestion (AI only if the privacy policy allows it, otherwise the run stops); automatic approval only under strict criteria; automatic export only after a valid approval and as a separate switch; every step is logged per document and safe against repeated or parallel jobs. Admins can configure a default tag per instance that is found or created (without owner) right before each export; if it cannot be resolved, the export stops before uploading.
- **FR-70** Automation rules (0.7.0, ADR-0019): each user configures ordered automations for own new uploads. Conditions: way in (web/API), one of the user's API keys (from the authentication), file kind, keywords in title or text, e-mail sender. Actions from a fixed list: privacy class (strictest of all matching rules wins), Paperless-ngx instance, metadata, suggestion (none, from rules, AI with a chosen model), automatic approval and automatic export as separate switches. Lowering the class, automatic AI, approval and export need the per-user permission "automation allowed" set by an admin. A dry run shows the effect on a document without side effects.
- **FR-69** Learned rules (0.7.0, ADR-0018): after a correction in the editor or chat DIGARTA offers "Remember as rule?"; a structured rule (conditions: correspondent, document type, keyword in title or text, e-mail sender; consequences: correspondent, document type, tags, custom field, task flag) is stored only after the user confirms it, personal per user and Paperless-ngx instance. Rules are applied deterministically when a suggestion is made (rule before AI, specific before general, ties shown as conflicts), stale rules are skipped and marked, the origin of each value is shown, and matching rules reach the AI prompt only as names and IDs within the privacy classes. A page "Rules" lists, searches, edits, enables, disables, reclassifies, tests and deletes rules.
- **FR-68** Task detail view (0.6.5, ADR-0017): a task opens in DIGARTA (`/tasks/{instance}/{id}`) from the task list and, via "Edit", from a transferred document. It shows the live document (metadata as in the review form, "Due on" shared with the invoice due date, instance, added date), saves only changed values after a conflict check, and "Done"/"Reopen" set the task field together with pending changes in one write. Preview: Paperless-ngx thumbnail through DIGARTA or only a link (admin setting). Unsaved changes are protected against leaving the page. Notes: all Paperless-ngx notes are shown; new ones are written in Markdown (toolbar, preview) and only the user's own notes can be deleted, after a confirmation; no editing (not offered by Paperless-ngx). Notes are rendered without HTML, with safe links only and no images. No AI calls.
- **FR-67** New correspondents (0.6.0, ADR-0016): the AI may propose a missing correspondent by name; DIGARTA compares it locally with existing ones and creates it in Paperless-ngx with the user's own token only after the user confirms ("create and apply"), then sets it in a new revision. The export still needs its own approval.
- **FR-66** Tasks (0.6.0, ADR-0015): a boolean Paperless-ngx custom field per instance marks documents as tasks; they are synced with the invoices, listed once in a task list together with open invoices (filter, stored per user), and can be completed, which sets only that field to false. The metadata editor shows the field as a "Task" checkbox; the AI may set it with a short reason that the user sees before approving.
- **FR-65** Paperless-ngx instance choice in the document view only with more than one connected instance; a saved instance that is no longer available is never replaced silently.
- **FR-60** Due date (0.3.0, ADR-0013): an optional fifth invoice field (date), editable, shown in the list with overdue/due-today status, sortable and filterable.
- **FR-59** Editing an invoice: the invoice fields and the correspondent at the top, all other custom fields below. Save writes to Paperless-ngx after a conflict check (`modified`), Cancel discards. Only an explicit Save writes.
- **FR-55** The UI shows the version and a link to the corresponding source code (AGPL-3.0 §13); the link is configurable for modified deployments.

## 4. Non-functional requirements

- **NFR-01 Security by design:** OWASP Top 10 addressed, see [SECURITY.md](SECURITY.md).
- **NFR-02 Privacy:** no document content leaves the system except to Paperless-ngx and to AI providers the user explicitly selects; external providers are visibly marked; logs contain no document content.
- **NFR-03 Resource efficiency:** the production NAS has enough RAM (16 GB), but a small footprint is an explicit design goal because the NAS also runs Paperless-ngx and other services. Initial targets (to be measured in M1/M7): all three containers together ≤ 500 MB RAM idle and ≤ 1.5 GB peak during OCR; hard memory limits per container (CPU limits are not possible on Synology DSM, whose kernel lacks CFS bandwidth control; CPU use is bounded by OCR concurrency and single-threaded Tesseract instead); OCR concurrency 1 by default; small images (no unneeded system packages); no idle polling that keeps the CPU awake.
- **NFR-04 Robustness:** jobs survive restarts; no step is lost or executed twice with side effects; all steps have timeouts.
- **NFR-05 Platforms:** container images for `linux/amd64` (production) and `linux/arm64` (development).
- **NFR-06 Maintainability:** modular monolith, typed code, automated tests, ADRs.
- **NFR-07 Internationalisation:** German and English **(decided 2026-12-01, #4)**. All UI strings are externalised (i18next/react-i18next, `frontend/src/locales/{de,en}.json`); a test enforces identical keys. The initial language follows the browser, English is the fallback, and an explicit choice is stored in the browser (later in the user profile).
- **NFR-08 Observability:** structured logs, health and readiness endpoints, visible job and document states.
- **NFR-09 Backup and recovery:** documented backup and tested restore **(decided 2026-12-03, #37, ADR-0012)**: Hyper Backup of the stopped stack, the encryption key backed up separately by hand, a manual restore test every six months ([docs/operations/backup.md](docs/operations/backup.md)); implementation and first restore test in #38/#39.
- **NFR-10 Future RAG:** database and text storage prepared for retrieval-augmented generation (ADR-0009).

## 5. Out of scope for version 1.0

Rule-based automation, further formats (images, Word), notifications, RAG, Synology SSO (the invoice overview became FR-57 to FR-59). See [ROADMAP.md](ROADMAP.md) (M8).
