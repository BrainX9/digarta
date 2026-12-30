# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.10.0] - 2026-12-30

Update: back up as usual, set `DIGARTA_VERSION=0.10.0` (or keep `latest`), then `docker compose pull && docker compose up -d`. `compose.yaml` is unchanged. Migration 0035 runs automatically and adds the invoice field to the invoice settings; existing settings keep recognising invoices by type only until an admin chooses a field (see `docs/guides/invoices.md`).

### Added

- Invoice page: the invoice document is shown next to the invoice details, so both can be checked without switching to Paperless-ngx. Every page, zoom and full screen as in the document preview; side by side from 1280 px, stacked on smaller screens. DIGARTA loads the PDF from Paperless-ngx with the user's own connection and stores nothing; if admins chose "link only" for previews, only the link to Paperless-ngx is shown (ADR-0025).
- Invoices can also be recognised by a yes/no custom field of Paperless-ngx (for example "Zahlungsaufforderung"; any name). Admins choose it per instance under "Invoices and tasks". A document is an invoice if its document type is chosen OR this field is yes; no, an empty value or a missing field never count. A document that matches both is listed once. Without the field, everything works as before (ADR-0025).
- API: `GET /api/v1/invoices/{instance_id}/{paperless_id}/document` (PDF), and the field `preview` in the invoice detail.
- API: field role `invoice` in the invoice settings and the invoice detail, `field_problems` in the invoice settings (mapped fields that were deleted or changed type in Paperless-ngx).

### Fixed

- Invoice settings: "Settings saved." vanished right after saving (the form was rebuilt with the new save time), so admins got no confirmation. Present since 0.2.0.
- Tasks and invoices on phones: with entries in the list, the page could be scrolled sideways (a hidden column label escaped the table's scroll area). The 0.9.0 check saw only empty lists.
- Document previews: pages already drawn shrink with the screen (for example a phone turned upright) instead of widening the page.

## [0.9.0] - 2026-12-29

Update: back up as usual, set `DIGARTA_VERSION=0.9.0` (or keep `latest`), then `docker compose pull && docker compose up -d`. No migrations, `compose.yaml` is unchanged. Every user starts with the status filter "All" on the invoice list; from then on, their last choice is kept.

### Added

- The invoice list remembers the last chosen status filter (all, open, paid) per user, across reloads and sign-ins. Choosing "All" resets it and is remembered too. New users start with "All" as before. If saving fails, the filter still applies and a short note says it was not saved.
- API: `GET /api/v1/invoices/view` additionally returns `status`; new `PUT /api/v1/invoices/view/status` stores it for the signed-in user.

### Changed

- Invoices and tasks use more of large screens: their pages grow with the window up to 1920 px (header and footer follow), with smaller side margins. Filters sit side by side as far as they fit, long titles wrap instead of widening the table. All other pages keep their width.
- The main navigation wraps on narrow screens instead of running off the side of phones.

### Security

- Dependency audit: CVE-2026-137940 in Pillow 13.0.0 (crash in `ImageMath` integer division, no fixed version yet) is accepted until a fix is released. DIGARTA does not use `ImageMath`.

## [0.8.1] - 2026-12-13

Update: back up as usual, set `DIGARTA_VERSION=0.8.1` (or keep `latest`), then `docker compose pull && docker compose up -d`. No migrations, `compose.yaml` is unchanged.

### Fixed

- OCR with OpenAI-compatible providers (LM Studio, IONOS and other hosters): the page image was sent with a doubled `data:image/png;base64,` prefix, so providers rejected the request ("The provider rejected the request") and the OCR test failed. Ollama was not affected.

## [0.8.0] - 2026-12-11

Update: back up as usual (database, data volume and the key file), set `DIGARTA_VERSION=0.8.0` (or keep `latest`), then `docker compose pull && docker compose up -d`; `compose.yaml` is unchanged. Migrations 0032 to 0034 run automatically:

- purged documents no longer block a new upload of the same file;
- existing AI models stay used for suggestions and chat and do no OCR until an admin enables it;
- chat proposals can be rejected.

Please note before updating:

- **API clients:** `POST /api/v1/documents/upload` answers **201** for a new document and **200** with `"duplicate": true` for a file you already uploaded (was 202 and 409). Scripts that check for exactly 202 or 409 must be adapted; the Apple Shortcuts from the guide keep working. Scan apps such as ScanPush now get an unambiguous confirmation (`docs/guides/scan-apps.md`).
- **Long AI provider keys** that were cut at 512 characters before cannot be recovered: enter them again under Administration → AI providers.
- **OCR models** are optional and need no extra container; without them nothing changes (`docs/guides/ocr-models.md`).
- Previews of scans that stayed empty work again without reprocessing.

### Added

- **OCR models** (ADR-0023): models of your AI providers with image input, for example in LM Studio on a Mac, in Ollama or at an LLM host, can recognise the text of scanned pages much better than Tesseract. No extra container is needed.
  - Admins switch on **Text recognition (OCR)** per model under Administration → AI providers and check it with **Test OCR**, which sends a synthetic image, never a document.
  - In a document, **Recognise text** reads the pages without a text layer, or all pages, with the chosen model. The text view marks those pages with "OCR model". The file itself never changes.
  - Automations can run OCR before the suggestion: new condition "Pages without a text layer" and new action "Recognise the text with an OCR model". This needs "automation allowed".
  - The privacy class is checked before every page; a model that may not see the document receives nothing. Models can also be limited to OCR or to suggestions. Migration 0033.
  - Guide: `docs/guides/ocr-models.md`.
- **Meaningful titles** (ADR-0024): the AI title replaces the title only when that one says nothing, for example `scan_001`, `IMG_1234` or "Scanned Document 8 Dec 2026". A meaningful file name or a title you set yourself stays; the editor then shows the AI's title with "Use it". The AI now follows a title guideline ("Stromrechnung - November 2026") and invents no names, numbers or dates.
- **Clearer chat:**
  - messages as speech bubbles (you on the right, the assistant on the left) in a scrolling history that follows the newest message;
  - every proposal as a card with its status (open, applied, rejected) and a table "field | before | new" with changed values highlighted;
  - besides **Apply** there is now **Reject**, and a rejected proposal can no longer be applied (migration 0034).

### Changed

- **Breaking for API clients — upload answers** (ADR-0022): `POST /api/v1/documents/upload` now answers **201 Created** with a `Location` header for a new document (was 202). Uploading the same file again answers **200 OK** with the existing document and `"duplicate": true` (was 409). Nothing is created or processed twice, so retries after a timeout are safe. The answer additionally carries `duplicate`, `privacy_class` and `document_url`; all earlier fields stay, and the error codes 400, 401, 413, 415, 429 and 507 are unchanged. Scripts that check for exactly 202 or 409 must accept 201 and 200; the Apple Shortcuts from the guide keep working. The web UI shows a repeated upload as "already uploaded" with a link to the document.
- A document purged after the retention period no longer blocks uploading the same file again (migration 0032).

### Fixed

- **Missing previews of scanned PDFs:** pages compressed with CCITT fax (G3/G4), JBIG2 or JPEG 2000, as scanners and scan apps produce them, stayed empty in the preview. PDF.js could not load its decoders for these formats. DIGARTA now serves them itself (without WebAssembly, the security policy is unchanged), together with CMaps and standard fonts. Existing documents show their preview again without being processed anew. A page that still cannot be drawn shows a note; the other pages stay visible.
- **Long AI provider keys** (for example IONOS tokens of about 800 characters) are no longer cut when pasted: keys of up to 4096 characters are stored and sent unchanged, longer ones are refused with a message. Keys that were cut before must be entered again.
- Validation errors (422) no longer echo the submitted values, so a rejected key, token or password is never sent back.
- The Paperless-ngx token field no longer cuts pasted input silently.

## [0.7.0] - 2026-12-08

Update: back up as usual (database, data volume and the key file), set `DIGARTA_VERSION=0.7.0` (or keep `latest`), then `docker compose pull && docker compose up -d`; `compose.yaml` is unchanged. Migrations 0028 to 0031 run automatically:

- existing users get "automation allowed" switched off; admins switch it on per user under Administration → Users;
- no default tag is set for any instance;
- open tasks and the tasks completed with DIGARTA since 0.6.0 are taken over into the task history (times that are not known stay empty).

Nothing changes for existing documents, invoices or settings until rules or automations are created.

### Added

- **Learned rules** (ADR-0018): after you correct metadata in the editor or chat, DIGARTA offers "Remember as rule?". You review the conditions (correspondent, document type, keyword in title or text, e-mail sender) and consequences (correspondent, document type, tags, custom field, task flag) and confirm; nothing is stored without that. Rules are personal and belong to one Paperless-ngx instance.
- DIGARTA applies matching rules itself to every new suggestion ("rule before AI", the more specific rule wins, ties are shown as conflicts) and offers **"Suggestion from rules"** without AI. "Check rules" shows what would apply without changing anything.
- **Origin of each value** in the metadata editor (AI, rule, chat, file name …).
- New page **Rules** to search, edit, enable, disable, reclassify, test and delete rules; stale rules (e.g. a deleted tag) are marked and not applied.
- AI suggestions get matching rules as "Known assignments and examples" (names and IDs only, never keywords), only for models allowed for the rule's and the document's privacy class.
- The difference between a suggestion and the approved revision is recorded as a learning basis (field names and IDs only). Migration 0028.
- **Automation rules** (ADR-0019) under Rules → Automations: conditions on the way in (web/API), one of your API keys, file kind, keywords and e-mail sender; actions from a fixed list (privacy class, Paperless-ngx instance, metadata, suggestion from rules or AI, automatic approval and automatic export as separate switches). Rules are ordered; the strictest privacy class always wins. A dry run shows what would happen with a document. Rules that depend only on the way in already set the privacy class at upload.
- **Automatic processing** (ADR-0019): after text recognition your automations decide on content conditions, set the final privacy class and start the suggestion (AI or from rules). With the separate switches a suggestion that meets strict criteria (nothing dropped, no rule conflict, correspondent and document type set) is approved automatically, and an approved document is transferred automatically, also after your own approval. If the privacy class does not allow the model, nothing is sent and the run stops. The document page shows the automation log.
- **Default tag** per Paperless-ngx instance (ADR-0020, Administration → Paperless-ngx instances): every transfer gets it; a missing tag is created once without owner; if it cannot be found or created, the transfer stops before uploading and can be retried. Migration 0030.
- **Task history** (ADR-0021): the task list has a status filter (open, done, all) that works with the other filters, sorting and paging; done tasks show when they were done. The task detail view has a **History** section: marked, edited (field names only), due date changed, done, reopened, and "marked as done in Paperless-ngx" when the sync sees that the task field was unset there. Failed attempts are listed too and never close a task. Migration 0031 takes over open tasks and the tasks you completed with DIGARTA since 0.6.0 (from the audit log) without inventing times.
- **Administration → Users** with the switch "automation allowed": without it, automations cannot lower the privacy class, ask an AI, approve or transfer. Uploads now remember which of your API keys was used. Migration 0029.

### Changed

- Development dependency `minimatch` updated to 11.0.10 (Dependabot alert #4, low; not part of the image).

### Fixed

- A timing-dependent test of the OCR sandbox no longer fails when a process vanishes while it is checked.
- A test for the last OCR attempt no longer fails on slow CI runners (its timeout was shorter than the switch to "processing").

## [0.6.5] - 2026-12-07

Update: back up as usual, set `DIGARTA_VERSION=0.6.5` (or keep `latest`), then `docker compose pull && docker compose up -d`; `compose.yaml` is unchanged. Migration 0027 runs automatically and sets the task preview to "thumbnail"; admins who do not want document thumbnails to pass through DIGARTA switch it to "link" under Administration → Invoices and tasks. Markdown notes are shown formatted in Paperless-ngx 3.5 and later.

### Added

- **Task detail view** (ADR-0017): a task opens in DIGARTA instead of Paperless-ngx. Edit title, date, ASN, correspondent, document type, tags and custom fields, set "Due on", mark it "Done" or "Reopen" it; pending changes and "Done" are saved together in one write, only changed values are sent, and a document changed meanwhile in Paperless-ngx is never overwritten. Unsaved changes are protected when leaving the page. `GET`/`PUT /api/v1/tasks/{instance_id}/{paperless_id}`.
- **"Edit" for transferred documents:** the document page links a completed transfer to the task detail view, so the task flag and other metadata can be changed after the transfer.
- **Notes in the task detail view** (ADR-0017): all Paperless-ngx notes of the document with author and time; write new notes in Markdown with a toolbar and preview; delete your own notes after a confirmation (Paperless-ngx cannot edit notes). Notes are rendered without HTML, with safe links only and without loading images. `GET`/`POST /api/v1/tasks/{instance_id}/{paperless_id}/notes`, `DELETE …/notes/{note_id}`. New frontend dependencies react-markdown 10.1.0 and remark-gfm 4.0.1 (MIT).
- **Preview setting** for admins (Administration → Invoices and tasks): Paperless-ngx thumbnail through DIGARTA (default, `GET …/thumbnail`, nothing stored) or only a link to Paperless-ngx. Migration 0027.

### Changed

- **Consistent wording for tasks:** the German interface says "Aufgabe"/"Aufgaben" everywhere (no more "Task-Feld"), the English one "Task"/"Tasks"; a test keeps it that way. API paths, database columns and the Paperless-ngx field name "Task" are unchanged.
- **One write path to Paperless-ngx** (ADR-0017): the invoice editor sends only changed values and nothing at all when nothing changed.
- The review form says when an instance has no task field instead of hiding the task checkbox silently.
- **Task list:** the title opens the task detail view, Paperless-ngx is a small icon link, and filters, sort order and page are kept in the URL (so "back" returns to the same list). "Due on" is now shown for tasks too, not only for open invoices.
- The administration tab "Invoices" is now "Invoices and tasks".

### Fixed

- Editing an invoice, "Done" in the task list and the bulk paid status could drop custom field values DIGARTA cannot display (very long texts, long document link lists) from the document in Paperless-ngx; every field DIGARTA does not change now goes back exactly as Paperless-ngx sent it.

## [0.6.0] - 2026-12-07

Update: back up as usual, set `DIGARTA_VERSION=0.6.0` (or keep `latest`), then `docker compose pull && docker compose up -d`; `compose.yaml` is unchanged. Migration 0026 runs automatically. To use tasks, an administrator maps or creates the "Task" field in the invoice settings of each Paperless-ngx instance.

### Added

- **Tasks** (ADR-0015, backend): admins map or create a boolean "Task" custom field per Paperless-ngx instance. The invoice sync also fetches documents marked as tasks; `GET /api/v1/tasks` lists them once together with open invoices (can be hidden, stored per user), and `POST …/complete` sets only the task field to false. Migration 0026.
- **Task page** "Tasks" in the navigation: marked documents and open invoices, filters, "show open invoices" (stored per user), "Done" without a dialog and a link to the invoice editor for open invoices.
- **Task checkbox** in the metadata editor when the instance has a task field.
- **New correspondents from the AI** (ADR-0016): suggestions and the chat may propose a missing correspondent by name. DIGARTA shows similar existing ones and creates it in Paperless-ngx with your own token only after "Create and apply", then sets it in a new revision (`POST /api/v1/documents/{id}/correspondents`). The export still needs your approval.
- **AI task detection:** suggestions and the chat may mark a document as a task with a short reason, shown with the suggestion; the user reviews it before the export.

### Changed

- Creating an invoice field is refused with `field_exists` when a custom field of that name already exists, so no duplicates are created.
- Chat messages (`ChatMessageInfo`) name their `instance_id`; revision reports may carry `reason`, `name` and `candidates`.

## [0.5.1] - 2026-12-06

Update: back up as usual, set `DIGARTA_VERSION=0.5.1` (or keep `latest`), then `docker compose pull && docker compose up -d`. No migration; `compose.yaml` is unchanged.

### Added

- Admins can change the limits of an AI model (context, output tokens, timeout) under Administration → AI providers. Reasoning models (for example in LM Studio) think before they answer and often need far more output tokens than the default of 1024.

### Fixed

- An answer cut off at the output limit now fails with its own message (`ai_output_truncated`) that names the fix, instead of the general "no usable answer".

## [0.5.0] - 2026-12-06

Update: back up as usual, set `DIGARTA_VERSION=0.5.0` (or keep `latest`), then `docker compose pull && docker compose up -d`; `compose.yaml` is unchanged since 0.4.0. Migration 0025 runs automatically.

**Important for the upgrade:** after updating, AI suggestions and the chat stay blocked until an administrator gives every AI model a privacy class (Administration → AI providers). This is intended: an unclassified model never receives document data.

### Added

- **Privacy classes** (ADR-0014): every document and every AI model connection has class 1 (green, high protection), 2 (orange) or 3 (red).
  - A model may process a document only if its class is at most the document's class; this is checked on the server right before data is sent.
  - New uploads get class 1, or the default an admin sets; existing documents become class 1.
  - The owner can raise the class at any time and lower it after a confirmation; the change applies to the text, suggestions and chat of that document.
  - Admins classify each model connection; new and existing models start as "not classified" and receive nothing.
  - Refusals and changes are recorded in the audit log without content.
  - The classes control future transfers; data already sent to a provider cannot be called back.
- **Model picker** for suggestions and chat: grouped by privacy class, with models not allowed for the document greyed out and their reason; the last used model is preselected only if it is allowed.

### Changed

- Document view: the Paperless-ngx instance choice only appears with more than one connected instance. If the saved instance is no longer available, DIGARTA asks for another one instead of switching silently.
- Migration 0025 adds the privacy classes.

## [0.4.0] - 2026-12-06

Update: back up as usual, replace `compose.yaml` with the one of this release (new health checks), set `DIGARTA_VERSION=0.4.0` (or keep `latest`), then `docker compose pull && docker compose up -d`. Migrations 0023 and 0024 run automatically. After the start the worker can take up to a minute to become healthy.

### Added

- Invoices: **mark several invoices as paid or open at once.**
  - Tick invoices (the choice stays when you change pages), the whole page, or "all N filtered invoices"; single ones can be deselected again.
  - After you confirm, DIGARTA changes only the field "Paid" in Paperless-ngx. "Paid on" and all other fields stay as they are.
  - The result shows how many were updated, already had that status or failed (with the reason), and failed ones can be retried.
  - At most 1,000 invoices per run.
  - Migration 0023 adds the tables for these runs.
- Invoices: **"Adjust view"** lets you choose which columns the list shows and in which order, including a new column "Paid on". It is stored per user, so it survives reloads and new sign-ins, and "Restore default" goes back. The title always stays. Migration 0024 adds the personal settings.

### Changed

- **Lower idle CPU:** lighter container health checks, every 60 s instead of 30 s. The app check is plain Python without loading DIGARTA. The worker check only reads a heartbeat file, with no Python and no new database connection. Measured idle averages: app 0.1 %, worker 0.3 % (see docs/operations/resources.md). Replace `compose.yaml` when updating.

## [0.3.0] - 2026-12-05

First release after the beta. The image now also gets the tag `latest`.

Update: back up as usual, replace `compose.yaml` with the one of this release, set `DIGARTA_VERSION=0.3.0`, then `docker compose pull && docker compose up -d`. Migration 0022 runs automatically. To use the due date, map or create the field under Administration → Invoices.

### Added

- Invoices: **due date**. Admins map or create a date field "Zahlungsziel" under Administration → Invoices. The list shows it with a status text (overdue, due today), can sort by it and filter by due state. A paid invoice is never overdue.
- Invoices: **sum of the open invoices** above the list. It covers all filtered invoices, not only the page, with one line per currency (no conversion) and the number of open invoices without an amount. Credits are subtracted.
- Invoices: **pages** with 25, 50 or 100 entries (remembered in the browser), page number and total.
- **Update hint for admins:** "Update available: X.Y.Z" with a link to the release notes appears in the footer when a newer stable release exists. GitHub is asked at most once a day, with a 5 s timeout and no personal or configuration data. Nothing is installed automatically. Switch it off with `DIGARTA_UPDATE_CHECK=false`.

### Changed

- Invoices: the instance column and filter (and the instance name on the edit page) only appear when you have more than one Paperless-ngx instance with invoices.
- The invoice list API returns one page with `total`, `page`, `page_size`, `open_totals`, `open_without_amount` and the filter choices. It accepts `due`, `sort`, `page`, `page_size` and `today`.
- Migration 0022 adds the due date field mapping (empty by default; nothing to do on upgrade).
- **End of the beta:** releases from 0.3.0 on are normal GitHub releases, and the image gets the tag `latest` (only for the highest stable version). Pre-releases are tagged `vX.Y.Z-rc.N` and never get `latest`.
- `compose.yaml`: `DIGARTA_VERSION` is optional; unset means `latest`. A fixed version is still recommended.

## [0.2.1] - 2026-12-05

Update: replace `compose.yaml` with the one of this release, set `DIGARTA_VERSION=0.2.1`, then `docker compose pull && docker compose up -d`.

### Changed

- New area **Administration** (admins only) with the sections Paperless-ngx instances, Invoices and AI providers. The invoice settings are shown directly, with an instance choice. The Paperless page now only shows the user's own connections, and `/ai-providers` leads to the new place.

### Fixed

- If Paperless-ngx returns the same entries for every page (page parameters dropped on the way, for example by a reverse proxy), DIGARTA no longer silently keeps only the first 25. Metadata refresh and invoice sync stop with the clear error `pagination_ignored`, and the Synology guide explains how to check and fix it. The guide also explains the most common cause of a short list: the Paperless-ngx token belongs to a user who may not see all objects.

## [0.2.0] - 2026-12-04

New: deleting documents and the invoice area (ADR-0013). Update: replace `compose.yaml` with the one of this release, set `DIGARTA_VERSION=0.2.0`, then `docker compose pull && docker compose up -d`; migrations `0019` to `0021` run at start-up. Then configure invoices per instance on the Paperless page (admins), see `docs/operations/synology.md` for updates.

### Added

- ADR-0013 invoice management and requirements FR-57 to FR-59 (0.2.0).
- Edit invoices (FR-59, #104): opening an invoice loads it live from Paperless-ngx. It shows the configured invoice fields and the correspondent at the top and all other custom fields below. **Save** writes to Paperless-ngx after a conflict check (`modified`; conflict -> reload); all fields are sent, because Paperless-ngx replaces the list. Values are validated like in the review. Audited as `invoice.update` without amounts.
- Invoice list (FR-58, #103): page "Rechnungen" with the invoices of the user's own connections. They are cached per connection, synced by button and every 6 hours, with all pages read and open-only queries. Filters: status, correspondent, document type and instance; per-instance sync status. Migration `0021`.
- Invoice configuration per Paperless-ngx instance (FR-57, #102): admins choose the invoice document types, whether only open invoices are fetched, and the custom fields Paid, Payment method, Amount and Paid on. A field can be chosen from the admin's own cache, or created in Paperless-ngx with the admin's own connection (Payment method with five preset options, Amount in EUR). Panel "Configure invoices" on the Paperless page. Migration `0020`.
- Delete documents (FR-56): a "Delete" button with confirmation in the document list and on the document page, and `DELETE /api/v1/documents/{id}`.
  - The document and everything belonging to it are removed from DIGARTA; Paperless-ngx stays unchanged.
  - Not possible while a transfer runs.
  - API keys can get the new scope `delete` ("May delete own documents"). Migration `0019`.

## [0.1.2] - 2026-12-04

Fixes from the first installation on a Synology DS723+. Update: replace `compose.yaml` with the one of this release, set `DIGARTA_VERSION=0.1.2`, then `docker compose pull && docker compose up -d`. Check that `.env` contains `DIGARTA_OUTBOUND_ALLOWED_PRIVATE` at most once.

### Fixed

- Only the first page of correspondents, document types, tags and custom fields was read when Paperless-ngx returned fewer entries per page than requested (25 instead of 100). DIGARTA now counts the entries it actually received. Use "Refresh now" on the Paperless page after updating.
- `compose.yaml` no longer sets `pids_limit` either (DSM has no PIDs cgroup and Docker warned on every start).
- `.env.example` no longer contains an empty `DIGARTA_OUTBOUND_ALLOWED_PRIVATE=` line, which silently overrode a value added earlier in `.env`.
- The login page warns when DIGARTA is opened over plain HTTP: secure session cookies are not stored there, so every request after signing in failed with 401.
- The Synology guide covers the first-run problems (key file, data permissions, HTTPS, allowlist).

## [0.1.1] - 2026-12-04

Fixes the start on Synology DSM. Update: replace `compose.yaml` with the one of this release, set `DIGARTA_VERSION=0.1.1`, then `docker compose pull && docker compose up -d` (`docs/operations/synology.md`).

### Fixed

- `compose.yaml` no longer sets `cpus:` limits: Docker on Synology DSM refuses them ("NanoCPUs can not be set … CPU CFS scheduler"), so the stack did not start there. Memory and process limits stay.

## [0.1.0] - 2026-12-04

First public version, released as **DIGARTA 0.1.0 Beta** (pre-release). Installation and updates on a Synology NAS: `docs/operations/synology.md`; backup and restore: `docs/operations/backup.md`. There is nothing to upgrade from.

### Added

- Security review (#41): OWASP ZAP baseline as `scripts/checks.sh zap` and CI job "ZAP baseline" (no High or Medium findings); the threat model in SECURITY.md covers AI providers, chat, retention and key handling.
- Project documentation skeleton: README, requirements, architecture, security, testing, roadmap, contributing guide, agent rules.
- Architecture Decision Records ADR-0001 to ADR-0009, accepted by the Product Owner on 2026-11-30.
- Dependency licence review (`docs/licensing.md`).
- Licence: AGPL-3.0-only.
- Verified dependency baseline: Python 3.14 (`.python-version`), Node.js 26 LTS (`.nvmrc`), pnpm 12.23.0 and PostgreSQL 18 with pgvector 0.8.7. Version table with licences, release dates and OSV status; verification of OCR without Ghostscript and of Procrastinate with psycopg 3, SQLAlchemy and Alembic (#3).
- Repository hygiene: `.gitignore`, `.dockerignore`, `.editorconfig`, Gitleaks configuration, issue and pull request templates, Claude Code project permissions.

#### Backend

- Backend skeleton (`backend/`, uv, Python 3.14): FastAPI application factory, validated settings (`DIGARTA_*`, secrets masked, inputs hidden in validation errors), JSON logging without bodies, query strings or HTTP client URLs, request IDs, `/healthz` and `/readyz` (#5).
- Database layer (#6):
  - Alembic migrations (async).
  - Declarative base with constraint naming convention, UUIDv7 primary keys, timestamps and optimistic locking (`version`).
  - `users` table with a case-insensitive unique username and a role column.
  - Append-only `audit_log` with allowlisted details.
  - Session dependency.
- Local authentication (#7):
  - Argon2id password hashing with rehash on login.
  - Server-side sessions with a hashed token, `__Host-` cookies, rotation, 2 h idle and 24 h absolute timeout.
  - Per-session CSRF token.
  - Temporary login throttling per username and per IP.
  - Roles `user` and `admin` (admins have no implicit access to other users' objects).
  - Authenticator interface prepared for API keys and OIDC.
  - Audit events.
  - `digarta create-user` CLI for the admin bootstrap.
- Job queue (#9):
  - Procrastinate schema via Alembic (merge revision `0003`).
  - `digarta worker` with an OCR loop (concurrency 1) and a general loop.
  - LISTEN/NOTIFY instead of continuous polling.
  - `defer_in_transaction()` for atomic enqueueing, and `with_timeout()` for hard task time limits.
  - Periodic tasks: clean-up of expired sessions and throttling rows, recovery of stalled jobs, removal of old jobs.
- Docker image and Compose stack (#10):
  - One multi-stage image for `app` and `worker`: non-root, Tesseract deu/eng, no Ghostscript/unpaper/pngquant/pip.
  - `compose.yaml` (production) and `compose.dev.yaml` with exactly three services, a read-only root filesystem, `cap_drop: ALL`, `no-new-privileges`, resource limits, health checks and log rotation.
  - New commands `digarta serve` (migrations plus server) and `digarta healthcheck app|worker`.
  - Idle footprint measured at about 203 MiB RAM for the whole stack.
- Personal API keys (#13, FR-05):
  - Format `dgk_<prefix>_<secret>` with a public 12-character prefix and a 256-bit secret; only the SHA-256 of the key is stored, and the comparison runs in constant time.
  - Scope `upload`; optional expiry (30, 90 or 365 days, or none; default 365); revocation keeps the record; last use is recorded at most once per minute.
  - `GET/POST /api/v1/api-keys` and `DELETE /api/v1/api-keys/{id}`, session and CSRF only; at most 25 active keys per user (`DIGARTA_API_KEYS_MAX_PER_USER`).
  - Bearer authentication is accepted only by endpoints that opt in with `require_scope()`; a request with an `Authorization` header is never authenticated by its session cookie (session endpoints reject it).
  - Audit events `api_key.create` and `api_key.revoke`; rejected keys are logged with their prefix only.
  - Keys of other users are indistinguishable from unknown keys (404), also for admins.
- File storage (#16):
  - One `data` volume (`/data`) with `originals/`, `derived/` and `tmp/`. Paths are built from document UUIDs only, with no symlinks and no traversal.
  - Originals are written once: streamed with a size limit and SHA-256, published atomically with `link`, mode 0440. The hash can be re-verified at any time.
  - Derived files are replaced atomically. Deleting a document removes all of its files.
  - Writes are refused below `DIGARTA_STORAGE_MIN_FREE_MB` (default 1024). Leftover partial writes are removed hourly.
  - `serve` and `worker` create the layout at start-up and stop with a clear message if `/data` is not writable. `/readyz` checks the storage too.
- Retention decision (#19, FR-54): document content is deleted 30 days after completion or discarding (configurable 0–365 days); a minimal record for duplicate detection and the audit log are kept. Implementation follows in #40.
- Upload endpoint `POST /api/v1/documents/upload` (#14, FR-11, FR-13):
  - Accepts a Bearer API key with scope `upload` or a web session with CSRF.
  - Streaming multipart parser (python-multipart, now a direct dependency) with exactly one `file` field; nothing is spooled to memory or `/tmp`.
  - Type detection from content only (PDF header, RFC 5322 e-mail headers). Size limit (default 100 MB) checked on `Content-Length` and while streaming.
  - Rate limit per user (default 60 attempts per 10 minutes, every attempt counts) and a free-space guard (507).
  - Per-user duplicate detection over SHA-256 with a unique index (409 with the existing document ID).
  - New `documents` table with all ADR-0003 states (only `RECEIVED` is used so far) and an `upload_throttle` table (migration `0005`).
  - Audit events `document.upload` for successes and rejections, without file names or content.
- Key rotation (#39, ADR-0005): `digarta rotate-key --new-key-file <file>` re-encrypts all stored Paperless-ngx tokens and AI keys in one transaction, refuses unreadable secrets without changes, and is audited. The procedure is in `docs/operations/backup.md`.
- Retention (#40, FR-54): the content of documents finished for `DIGARTA_RETENTION_DAYS` (default 30) is deleted hourly, keeping a minimal record for duplicate detection. Audited as `document.purge`; the document page shows a notice. Migration `0018`.
- Synology guide and resource measurement (#38, NFR-03):
  - `docs/operations/synology.md` covers installation and updates on an x86_64 Synology, with example paths only.
  - `compose.yaml` accepts `DIGARTA_DB_DIR` and `DIGARTA_DATA_DIR`, so the database and documents can live in folders (for Hyper Backup).
  - `scripts/measure-resources.sh`, `scripts/checks.sh measure` and the workflow "Resource measurement" measure the stack. x86_64 result: 241 MiB idle and 442 MiB peak during OCR (targets 500 MB / 1.5 GB).
- Backup and recovery concept (#37, ADR-0012, NFR-09): Hyper Backup of the stopped stack (`db/` and `data/` together), the encryption key backed up separately by hand, a manual restore test every six months with a checklist (`docs/operations/backup.md`).
- Review aids and end-to-end test (#36):
  - The revision history shows what each revision changed.
  - The approval dialog shows what differs from the latest AI or chat result.
  - The confirmation "Saved as revision N" no longer disappears when the form reloads for the new revision (found by the end-to-end test).
  - `scripts/checks.sh e2e` and the CI job "End-to-end" run the whole flow in the browser against the built image, a real Paperless-ngx and a simulated AI provider. The flow covers upload, OCR, AI suggestion, streamed chat, review, approval and transfer, checked in Paperless-ngx.
- Metadata chat (#35, FR-35, ADR-0008):
  - Owners refine the metadata in a chat on the document page; the answer streams in while the model writes.
  - Changes are proposed with readable values and dropped parts; **Apply** saves them as a revision with source `chat`.
  - The chat never changes the document's state, approves or exports.
  - History per document, owner only; one turn at a time.
  - Streaming support in the provider interface (OpenAI-compatible server-sent events, Ollama NDJSON) and in the outbound client.
  - Migration `0017`.
- Prompt-injection test corpus (#34, SECURITY.md):
  - Twelve synthetic attack documents (PDF and e-mail) run through upload, real extraction and a suggestion by a model that obeys them.
  - The tests prove that no approval, export, outbound request, permission or settings change can be triggered.
  - Fence-like markers in the document text are now neutralised regardless of case, spaces, look-alike characters and invisible characters.
- External AI controls (#33, FR-32, ADR-0008):
  - A kill switch on the *KI-Anbieter* page blocks every external provider at once. It is effective right before each call, so suggestions already waiting send nothing; local models keep working.
  - Disabled or removed providers and models are checked at the same point.
  - External models are labelled in the model choice, on suggestions and in the revision history. Revisions record `ai_external`.
  - Every AI call is audited (`ai.call`: provider, model, external, outcome, token counts), never with content. Migration `0016`.
- AI suggestions (#32, FR-33, FR-34, ADR-0008):
  - "Vorschlag erstellen" on the document page asks an enabled model for title, date, correspondent, document type, tags and custom fields. External models are marked.
  - The prompt fences the document text as untrusted data. IDs are restricted by the JSON schema (`enum`) and checked again by DIGARTA. Invalid parts are dropped and listed on the revision; the text is shortened to fit the model.
  - The result is always just a new revision with source `ai`. It is never approved or exported.
  - Provider errors fail the AI stage with their own codes; a retry returns to "Bereit zur Analyse". All stages are retryable now (`not_supported_yet` is gone).
  - Migration `0015` (`model_id` and `report` on revisions).
  - Fixed while testing: the stored revision re-reads the document under its lock, so a change made while the model answers is not overwritten.
- AI providers (#31, FR-31, ADR-0008):
  - One provider interface with adapters for OpenAI-compatible APIs and Ollama, and a fake provider for tests. A shared contract test suite runs against all three.
  - Structured output through a JSON schema (or JSON mode). Errors are reported as codes only.
  - Input is estimated before sending, and requests that cannot fit are refused without being sent. Per-model timeouts and a 2 MB answer limit apply. All calls go through the SSRF-protected outbound client.
  - Admins manage providers and models on the new *KI-Anbieter* page and API: encrypted, write-only API keys; model discovery with context size; limits per model; enabling and disabling. Public addresses are always external. Migration `0014`.
  - Users list the enabled models (`GET /api/v1/ai/models`).
- Transfer to Paperless-ngx (#29, FR-44, FR-45, ADR-0007):
  - "An Paperless übertragen" on an approved document uploads exactly the approved revision (with all metadata) and follows the Paperless-ngx task until it reports the document. Only then is the document COMPLETED, with a link to it in Paperless-ngx.
  - Every attempt is recorded before the upload (`document_exports`, migration `0013`). An interrupted or unclear upload is reconciled by task and by SHA-256 checksum and is never uploaded a second time.
  - A duplicate reported by Paperless-ngx completes as "already present", and the existing document stays unchanged.
  - Export failures are retryable through reconciliation, and the 5-minute reconciler resumes lost export jobs.
  - The outbound client gains multipart uploads, a per-request deadline, and a distinction between "not sent" and "maybe arrived" errors.
  - New tests against a real Paperless-ngx 3.5.1 with Valkey in Testcontainers (`scripts/checks.sh paperless`, new CI job "Paperless-ngx integration").
- Metadata revisions and approval (#28, FR-42, FR-43, ADR-0003):
  - The document page has a metadata form for Paperless-ngx: instance, title, date, correspondent, document type, tags, ASN and custom fields of every type, with choices from the user's own metadata cache.
  - Every save creates an immutable revision (`document_revisions`, migration `0012`). IDs and values are validated against the cache, with field-level errors, and stale edits are refused (`revision_outdated`).
  - Approval binds exactly the current revision to the document's SHA-256, the user and the time (`document_approvals`). The file is hashed again first. A later change or a withdrawal invalidates the approval and returns the document to review.
  - Database triggers keep revisions and approvals append-only; they disappear only with their document. The actions are audited.
- Paperless-ngx metadata cache (#27, FR-40, ADR-0011):
  - Correspondents, document types, tags and custom fields are cached per connection, with the connection's own token, so the cache respects the user's Paperless-ngx permissions (migration `0011`).
  - Refreshed by the worker after a token is saved, on request and every 6 hours (`DIGARTA_PAPERLESS_METADATA_MAX_AGE_MINUTES`). Page URLs are built by DIGARTA, at most 10 000 entries per kind, invalid entries are skipped, and failed refreshes keep the previous state with an error code.
  - A new token or instance URL empties the cache at once.
  - `GET /api/v1/paperless/instances/{id}/metadata` and `POST …/metadata/refresh`; the *Paperless* page shows counts, the time of the last update and an "Update now" button.
  - The outbound client takes query parameters separately (`params`), so URLs are still checked without a query string.
  - A list the Paperless user may not read (403) stays empty instead of failing the refresh.
- Paperless-ngx instances and connections (#26, ADR-0011, ADR-0005):
  - Admins manage instances (`/api/v1/admin/paperless-instances`); every user saves, checks and removes their own API token (`/api/v1/paperless/instances/{id}/connection`). Tokens are checked against `GET /api/profile/` before they are stored, never returned and never logged; the Paperless user name is read from `GET /api/ui_settings/` when the user may view UI settings.
  - Minimum supported version: Paperless-ngx 3.0 (API version 10).
  - Encryption of stored credentials: AES-256-GCM bound to the row, master key from `DIGARTA_SECRET_KEY_FILE`, new command `digarta generate-key`. Compose mounts the key as a Docker secret from `./secrets/digarta.key`.
  - SSRF protection for every outbound request: checks after DNS resolution, connection to the checked address, private targets only through `DIGARTA_OUTBOUND_ALLOWED_PRIVATE`, HTTPS for public targets, no redirects, no proxies, size and time limits.
  - Token checks are rate-limited per user. Migration `0010` adds `paperless_instances`, `paperless_connections` and `paperless_check_throttle`.
  - New *Paperless* page: connection status, token entry, check and removal for every user; instance management for admins.
  - New runtime dependencies: httpx2 2.16.2 (previously a development dependency at 2.17.0) and cryptography 50.0.2 (previously transitive).
  - **Upgrade note:** Compose now needs the key file `secrets/digarta.key` (see `docs/operations/docker.md`).
- Retry of failed processing (#24, FR-51, ADR-0003):
  - `POST /api/v1/documents/{id}/retry` returns a failed document to the entry state of its stage and enqueues the job in the same transaction.
  - Only errors that another attempt can overcome are retryable, AI and export stages follow later, and retries count against the upload rate limit. Retries are audited.
  - The API reports `attempt` and `retryable`. The document page and the list show the failed attempts and a "Try again" button.
- Document page with preview (#23, FR-23):
  - The document name in the list opens `/documents/{id}`. The page shows state, error, a link to the parent e-mail and the e-mail's attachments.
  - A PDF.js preview (pages rendered as they scroll into view, zoom from 50 to 200 %) and the extracted text per page, with OCR pages marked.
  - `GET /api/v1/documents/{id}/preview` (OCR PDF, original or e-mail body PDF, never the raw `.eml`; download and sandbox headers) and `GET /api/v1/documents/{id}/texts`. Both are owner and session only.
  - PDF.js runs without scripting, XFA, WebAssembly or annotation layer, in a lazily loaded chunk, with the CSP unchanged.
  - New dependency: pdfjs-dist 6.5.438 (Apache-2.0).
- E-mail processing (#22, ADR-0010):
  - E-mails are parsed in the sandbox, with limits of 200 parts and depth 10 and bounded attachment sizes.
  - HTML is reduced to plain text: no scripts, attributes or remote content.
  - Headers are decoded and cleaned, and forwarded messages are appended.
  - The body is rendered as a PDF with DejaVu Sans (`body.pdf`), and its text is stored per page.
  - Every attachment is listed. PDF attachments, recognised by content, can be taken over as child documents (`parent_id`, source `email`) through `POST /api/v1/documents/{id}/attachments/{n}/import`. Processing starts at once; duplicates and repeated take-overs answer 409, and take-overs are audited.
  - New error codes `email_invalid` and `email_too_complex`; migration `0009`.
  - The documents page shows the attachments of processed e-mails, offers the take-over, and marks child documents.
  - The image self-test also renders an e-mail with umlauts and checks its PDF attachment.
  - `fonts-dejavu-core` is now an explicit image package.
- Text extraction and OCR (#21, ADR-0006, ADR-0009):
  - PDFs are processed in a restricted sandbox subprocess, with limits on memory, CPU, file size and processes, a wall-clock timeout that kills the process group, a private work directory and no secrets in its environment.
  - Native text is taken per page with pypdf. Only pages without text are OCRed with OCRmyPDF and Tesseract (deu+eng, one thread, no Ghostscript).
  - Text is stored per page in `document_texts` with its source (native or OCR), language and an extraction version (migration `0008`). It is written in the same transaction as the state change, and a retry replaces it. The OCR PDF is kept as the derived file `ocr.pdf`.
  - The original is verified before and after processing.
  - New error codes: `pdf_encrypted`, `pdf_invalid`, `too_many_pages`, `processing_resource_limit`.
  - New settings `DIGARTA_OCR_*`, including `DIGARTA_OCR_CONCURRENCY` (default 1).
  - `digarta ocr-selftest` runs real OCR in the image check on amd64 and arm64.
  - New runtime dependencies: ocrmypdf 17.14.2 and pypdf 7.1.1. Four transitive packages are constrained to releases that are at least 7 days old.
  - Fixed: the processing tests of #20 used a fixed time of day and failed once the wall clock passed 14:00 UTC.
- Document state machine (#20, ADR-0003):
  - A pure transition function that mirrors ADR-0003, and a single service that persists changes with optimistic locking. Failure details (`failed_stage`, `error_code`, `attempt`) are kept in migration `0007`.
  - Uploads now enqueue processing in the same transaction and answer with state `OCR_PENDING`.
  - The idempotent `process_document` job (queue `ocr`) verifies the original and moves the document to `READY_FOR_ANALYSIS`. It makes 3 attempts of 15 minutes each and then sets `FAILED` with an error code.
  - The `reconcile_documents` job runs at worker start and every 5 minutes. It re-enqueues lost jobs and fails interrupted processing.
  - The documents page refreshes every 5 seconds while documents are being processed, and explains failures with the failed step.
  - New development dependency: Hypothesis (property-based tests).
- Personal document queue API (#15): `GET /api/v1/documents` (newest first, keyset pagination with `before`, 1–100 per page) and `GET /api/v1/documents/{id}`, session only and own documents only (admins included; foreign IDs give 404). Index `(owner_id, id)` (migration `0006`).

#### Frontend

- Frontend skeleton (#8):
  - React, TypeScript, Vite, Tailwind CSS and shadcn/ui components.
  - Login page with validation, error and lock-out messages; sign-out with the CSRF token.
  - Protected start page; redirects only to paths inside the app.
  - Footer with version and source code link (FR-55, `GET /api/v1/meta`, `DIGARTA_SOURCE_URL`).
  - German and English UI (#4); the browser language is used by default, and the choice is remembered.
  - Typed API client generated from the backend's OpenAPI schema (`digarta openapi`, `pnpm api:generate`).
- ADR-0010 (#18): an e-mail's body always becomes its own document, and PDF attachments can be selected as child documents (FR-14).
- ADR-0011 (#25): admins configure Paperless-ngx instances and every user stores their own API token (FR-41); private outbound targets are allowed only through an environment allowlist.
- ADR-0008 addendum (#30): admins manage AI providers, models and their API keys centrally (encrypted, write-only); all users may use every enabled model, external ones labelled, audited and covered by a global kill switch.
- Guide for uploading from Apple Shortcuts via the share sheet and the document scanner, with security notes on storing and revoking API keys (#17, `docs/guides/apple-shortcuts.md`).
- Documents page (#15, FR-10, FR-12) replaces the start page:
  - Upload by drag and drop or file selection. Files are uploaded one after another with a progress bar (XMLHttpRequest). Rejections are explained per file (duplicate, too large, empty, wrong type, incomplete, too many uploads with waiting time, storage full, session expired), and failed uploads can be retried.
  - Files that are empty or larger than the server limit are rejected before sending; `GET /api/v1/meta` now includes `upload_max_bytes`.
  - The personal queue lists name, type, size, upload time, source (web or API) and a state badge for all 13 states in German and English, with "load more" paging.
- API keys page (#13): create a key and copy it once, list keys with status and last use, revoke with confirmation; navigation in the header.
- The app serves the built frontend: hashed assets are cached for a year, `index.html` is always revalidated, and client routes fall back to `index.html` (API paths never do).
- Security headers on every response: a strict Content-Security-Policy without inline scripts, `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy`, `X-Frame-Options`, COOP and CORP.
- The image gains a frontend build stage; Node.js is not part of the runtime image.

#### Continuous integration

- CI quality gates in GitHub Actions (#11):
  - Lint and strict type checks, unit/API/integration tests with coverage, Bandit and Semgrep, pip-audit, Gitleaks over the whole history, zizmor for the workflows.
  - Image build on native amd64 and arm64 runners with Hadolint, a smoke test and Trivy (image and Dockerfile). Only findings with an available fix block; a nightly run also lists unfixed ones.
  - `scripts/checks.sh` runs the same checks locally.
  - Third-party actions pinned by commit SHA, tool images by digest (`ci/tools/`), least-privilege token permissions.
  - Dependabot for uv, npm, Docker, Docker Compose and GitHub Actions with a 7-day cooldown.
  - Frontend gates (ESLint, Prettier, tsc, Vitest, pnpm audit) and a check that the generated API client is up to date (#8).
- Release scheme for the first public version `0.1.0` (Beta) documented in `docs/releasing.md`.
- Release workflow (#12): a tag `vX.Y.Z` runs all CI gates, verifies the version, builds `linux/amd64` and `linux/arm64` on native runners, scans each digest with Trivy before tagging, publishes a multi-arch image to `ghcr.io/brainx9/digarta` with BuildKit SBOM and provenance plus a GitHub-signed build provenance attestation, and creates the GitHub release (pre-release during the beta) with notes from the CHANGELOG and SBOM files. Manual runs are dry runs.

### Changed

- `compose.yaml` requires `DIGARTA_VERSION` instead of defaulting to `latest`.
