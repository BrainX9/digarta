# ADR-0015: Tasks

- Status: accepted
- Date: 2026-12-06
- Version: 0.6.0

## Context

Users want one list of documents that still need an action: an invoice to pay, a letter to answer, a form to fill in. Paperless-ngx has no task concept, but it has custom fields, and DIGARTA already keeps a per-connection cache of invoices (ADR-0013). Complex task management (subtasks, priorities, reminders, assignment, rules) is out of scope for 0.6.0.

## Decision

Decided by the Product Owner on 2026-12-06.

1. **Marker:** a boolean Paperless-ngx custom field per instance (role `task`, created as "Task"), set by an admin on the invoice settings page like the other field roles. `true` marks a task; `false`, an empty value or a missing field mean "no task". Without a configured field everything works as before.
2. **No duplicate fields:** creating a field is refused with `field_exists` when the admin's metadata cache already has a custom field of that name (any role, since 0.6.0); the admin maps the existing one instead.
3. **Sync:** the existing invoice sync (same button, same worker job, the user's own token) runs a second query for documents with `task = true`, of any document type. Results are stored once per `(connection, Paperless-ngx ID)`, so a document that is both an invoice and a task, or appears on two pages, is cached once, and the same ID on two instances stays two documents. The cache is still replaced as a whole: a document whose marker was removed, or that was deleted in Paperless-ngx, disappears from DIGARTA after the next successful sync; nothing is deleted in Paperless-ngx.
4. **Invoice list unchanged:** it shows only rows that match the invoice rules (invoice type and, with "only open", not paid).
5. **Task list:**

   | Task marker | Open invoice | Open invoices shown | Open invoices hidden |
   |---|---|---|---|
   | yes | yes | shown (both) | shown (both) |
   | yes | no | shown (task) | shown (task) |
   | no | yes | shown (invoice) | hidden |
   | no | no | hidden | hidden |

   "Open" means what it means for invoices: the paid field is not true (an unknown status counts as open). "Show open invoices" is on by default and stored per user. The payment status is changed only in the invoice editor; the task list links there.
6. **Completing a task:** `POST /api/v1/tasks/{instance}/{paperless_id}/complete` reads the document live, sets only the task field to `false` and sends every other field back unchanged (PATCH replaces the list), with the user's own token. The payment status is never touched. No confirmation dialog (decided by the PO): the step is reversible. The cache changes only after Paperless-ngx confirmed; an error never reports success. An already completed task returns `changed: false` without writing. Every completion is audited (`task.complete`, no content).
7. **Task page:** "Tasks" in the main navigation lists the rows of the table above with the kind (task, open invoice, both), the due date for invoices, filters for correspondent, document type and instance, and the "show open invoices" switch. The title opens the document in Paperless-ngx; rows with an open invoice link to the invoice editor; rows with a task have a "Done" button.
8. **Metadata editor:** when the instance has a task field that the user's token can see, the editor shows it as one "Task" checkbox instead of a custom field (`task_field` in `GET /api/v1/paperless/instances/{id}/metadata`). Unticking sets the field to false.
9. **AI detection:** with a task field, the prompt describes it as "the task flag" (true only if the document still needs an action from its owner: pay, reply, sign, cancel, keep a deadline) and the schema adds a required, nullable `task_reason` (at most 300 characters). The value is validated like any other custom field. When the answer sets the field to true, the revision report gets an entry `{"field": "task", "code": "task", "reason": …}` (control characters removed), shown with the suggestion. In the chat the entry appears only when the proposal sets the field. The reason is untrusted model output: it is only displayed as text and never controls anything.

## Security

- Only the user's own cached documents can be completed (404 otherwise); session plus CSRF or an API key, like invoice edits.
- Paperless-ngx checks the user's own permissions; a refusal (for example `permission_denied`) is shown and nothing changes in DIGARTA.
- The AI never writes the marker to Paperless-ngx; it can only propose it in a revision that the user reviews and approves for export.

## Consequences

- Migration 0026 adds `invoice_settings.task_field_id`.
- One more Paperless-ngx query per sync and connection when a task field is set; the 10,000 document limit covers invoices and tasks together.
- Between reading and writing a completion lie a few milliseconds; a change in Paperless-ngx exactly then is overwritten, as for invoice edits.

## Alternatives considered

- A select or string field with states: more flexible, but more to configure; a boolean is enough for 0.6.0.
- Own task entities in DIGARTA: would duplicate Paperless-ngx data and need their own sync; rejected.
- A separate sync for tasks: more jobs and buttons for the same data; rejected.
