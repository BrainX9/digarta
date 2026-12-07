# ADR-0017: Task detail view and editing Paperless-ngx documents

- Status: accepted (0.6.5 sprints 1, 2a and 2b)
- Date: 2026-12-07
- Version: 0.6.5

## Context

0.6.0 (ADR-0015) lists tasks and open invoices and opens a task in Paperless-ngx. For 0.6.5 the PO wants tasks opened and edited inside DIGARTA (metadata, "Due on", "Done", Paperless-ngx notes in Markdown), the task flag reachable from transferred documents too, and one consistent name: "Aufgabe" in German, "Task" in English.

Facts checked in the Paperless-ngx source (3.5.1): notes have `GET`, `POST` and `DELETE ?id=` on `/api/documents/{id}/notes/`, but **no edit**; reading needs `view_document`, creating and deleting need `change_document` (for any note). Since 3.5.0 a note has a `format` (`plain` or `markdown`); older versions ignore it.

## Decision

1. **One write path.** `invoices/editing.save_document` is the only way DIGARTA changes a Paperless-ngx document (invoice editor, task detail view, "Done"/"Reopen"). It
   - accepts only the top-level fields of `EDITABLE` (title, created, correspondent, document type, tags, ASN) and custom fields to set or remove; anything else is a programming error (no mass assignment);
   - loads the document again and refuses with `conflict` if `modified` differs;
   - sends only values that differ from the current state, nothing at all if none do;
   - validates only changed values against the user's metadata cache, so values that were already there (for example a tag the user cannot see) stay untouched;
   - builds the `custom_fields` list from the raw answer of Paperless-ngx, so every field DIGARTA does not change goes back exactly as it was (also values the cache cannot hold); the same applies to "Done" in the list and to bulk paid status;
   - updates the cache row only after Paperless-ngx confirmed the change and audits `paperless_document.update` (or `invoice.update`) with the number of changed fields, without values.
2. **Access.** A Paperless-ngx document is reachable through the user's own connection only, and only if it is in the user's own cache (invoice or task) or, for the task detail view, if the user transferred exactly this document to exactly this instance with DIGARTA (completed export). Instance ID and document ID are always checked together; everything else is 404. Paperless-ngx checks the user's rights again with the user's own token.
3. **Terminology.** The UI says "Aufgabe"/"Aufgaben" in German and "Task"/"Tasks" in English; a test keeps the other word out of each locale. Technical names (API paths, database columns, the Paperless-ngx field name "Task" created by DIGARTA) stay unchanged.
4. **Task flag.** Before the transfer it is the existing checkbox of the review form (saved with "Save"); if the instance has no task field, the form says so. After the transfer it is edited in the task detail view.

5. **Task detail view (sprint 2a).** `GET`/`PUT /api/v1/tasks/{instance_id}/{paperless_id}` (session and CSRF only, no API keys) read the document live and write the whole form through `save_document`:
   - The request model is a strict allowlist (`extra="forbid"`): title, created, correspondent, document type, tags, ASN, custom fields, `modified` and `task`. Owner, permissions, content and storage path cannot be sent.
   - The custom fields of the form replace the ones DIGARTA can show (a missing one was removed by the user); values DIGARTA cannot show are listed as `locked_fields`, never removed and never offered to add.
   - `task: false` is "Done", `task: true` "Reopen", `null` leaves the task field alone. Pending form changes and the task field go out in **one** PATCH, so there is no partial success. Without a task field "Done" is refused with `not_configured`.
   - "Due on" is the invoice due date field (`due_on_field_id`) for every document; the task list now shows it for tasks too. For invoices the view says that it is also the payment due date.
   - A transferred document that becomes a task is not yet in the cache; DIGARTA requests a sync of that connection so the task list shows it.
6. **Preview** is an admin setting in `system_settings.task_preview` (migration 0027, `GET`/`PUT /api/v1/admin/settings/tasks`): `thumbnail` (default) or `link`. With `thumbnail`, `GET …/thumbnail` fetches `/api/documents/{id}/thumb/` with the user's own token through the outbound client (SSRF protection), at most 2 MB, passes it on only if its first bytes are PNG, JPEG or WebP (the type sent to the browser is the detected one), and answers with `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff` and a sandbox CSP. Nothing is stored. With `link` the endpoint answers 404 and the view shows only "Open in Paperless-ngx", which is always present as a secondary action.
7. **Navigation.** The title in the task list opens the detail view; filters, sort order and page are kept in the URL, so "back to tasks" returns to the same list. Paperless-ngx is a small icon link. Leaving the view with unsaved changes asks first (router blocker and `beforeunload`).

8. **Notes (sprint 2b).** `GET`/`POST /api/v1/tasks/{instance_id}/{paperless_id}/notes` and `DELETE …/notes/{note_id}`, with the same access rule and the user's own token:
   - All notes are shown, newest first, with author and time. New notes are sent as `{"note": …, "format": "markdown"}` (at most 10,000 characters after cleaning: line breaks normalised, control characters and bidi overrides removed; an empty note is refused).
   - Paperless-ngx cannot edit notes, so DIGARTA offers no edit and never deletes and recreates a note.
   - Delete is allowed for **own notes only**: DIGARTA loads the notes again, the note must belong to this document, and its author ID must equal the token's Paperless-ngx user ID read live from `/api/ui_settings/`. Otherwise 403 (`not_own`, or `owner_unknown` if the token may not read its user settings); nothing is deleted. The list marks own notes by the user name stored with the connection.
   - Audit events `paperless_note.create` (size only) and `paperless_note.delete` (note ID) never contain note text.
9. **Markdown rendering.** One component (`Markdown.tsx`, react-markdown with remark-gfm) renders note text, which is untrusted: raw HTML is skipped, links keep only `http`, `https` and `mailto` (others become text) and open with `rel="noopener noreferrer nofollow"`, images are never loaded but shown as a link labelled with their alt text, task-list checkboxes are read-only. Notes stored as plain text (older notes, Paperless-ngx before 3.5) are shown as plain text with their line breaks. The editor is a textarea with a toolbar (heading, bold, italic, lists, checklist, link, quote, code) and a preview tab; a note being written is protected against leaving the page like unsaved form changes. Notes are saved separately from the form.

## Consequences

- Saving without a change makes no write request; the invoice editor behaves the same.
- A conflict asks the user to reload instead of overwriting newer changes made in Paperless-ngx.
- Owner and permissions are not shown: Paperless-ngx returns only a user ID, and resolving names needs extra rights the user's token may not have.
- With the thumbnail preview, a small rendering of the document passes through DIGARTA (in memory only); admins who do not want that choose `link`.
- Notes of other users can only be deleted in Paperless-ngx itself; users whose token may not read its user settings cannot delete notes in DIGARTA.
- Paperless-ngx before 3.5 ignores `format` and shows Markdown notes as raw text.
