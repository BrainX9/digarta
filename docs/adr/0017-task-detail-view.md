# ADR-0017: Task detail view and editing Paperless-ngx documents

- Status: accepted (sprint 1 of 0.6.5; extended in later sprints)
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

## Consequences

- Saving without a change makes no write request; the invoice editor behaves the same.
- A conflict asks the user to reload instead of overwriting newer changes made in Paperless-ngx.
