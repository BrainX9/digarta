# ADR-0021: Task records and task history

- Status: accepted (0.7.0 sprint 3)
- Date: 2026-12-08
- Version: 0.7.0

## Context

Since 0.6.0 the task list shows documents whose task field in Paperless-ngx is true (ADR-0015). The invoice/task cache is replaced on every sync, so a task that was done disappears without a trace: users cannot see what they completed, when, or whether an attempt failed.

## Decision

Decided by the Product Owner on 2026-12-07.

1. **Paperless-ngx stays the truth for "open".** The task field decides whether a task is open. DIGARTA does not keep its own task state that could contradict Paperless-ngx.

2. **Task records** (`task_records`, primary key connection + Paperless-ngx document ID) remember every document that was a task for this user and instance: last known status (`open`/`done`), when it was marked (`flagged_at`, NULL if not known), when it was done (`done_at`), and a snapshot of title, correspondent, document type and date for the list. The record belongs to the user's connection; deleting the connection or the instance deletes it (cascade).

3. **Task history** (`task_events`): one row per event: `flagged`, `edited`, `due_changed`, `done`, `reopened`, `removed` (the task field was unset in Paperless-ngx). Each row has the outcome (`success`/`failure`, with an error code), the origin (`digarta`, `paperless` = seen by the sync, `import`), the acting user and, for edits, **field names only** (`title`, `custom_fields.<id>`). Values, notes and document text are never stored.

4. **Write points**
   - "Done" in the task list and every save in the task detail view (done, reopen, due date, other fields). A status changes only after Paperless-ngx confirmed the change; a failed attempt (conflict, permission, network) is recorded as `failure` and leaves the status as it was.
   - The invoice/task sync, **only when it is complete** (no error, not truncated): a newly marked task becomes `flagged`, a done task marked again becomes `reopened`, an open task no longer marked becomes `removed` (done outside DIGARTA). An incomplete sync never closes anything.
   - Opening a task refreshes the snapshot of a tracked task.

5. **Status filter:** `GET /api/v1/tasks?status=open|done|all` (default `open`). Open tasks come from the cache as before; done tasks from the task records. Filters, sorting and paging work on the combined list on the server. Done tasks have no "Done" button; the detail view shows a "History" section (`GET /api/v1/tasks/{instance}/{id}/history`, newest first, at most 200 events). Only the user's own records are visible; admins see no other user's tasks.

6. **Retention:** unlimited, until the connection or the instance is removed.

7. **Migration 0031** takes over existing tasks without inventing times:
   - open tasks from the cache: status open, `flagged_at` NULL ("marked since: unknown");
   - tasks completed with DIGARTA since 0.6.0, from the audit log (`task.complete`, success): status done with the real time and one `done` event of origin `import`. Their title is unknown and shown as "Document #ID" until the task is opened once.

## Consequences

- Users see what they completed and what happened to a task, also when it was done in Paperless-ngx directly (as "marked as done in Paperless-ngx", at the time of the sync).
- One extra upsert per sync for each task; the sync stays a single transaction.
- Changes made in Paperless-ngx between two syncs are recorded as one event at sync time; intermediate states are not visible. Edits made outside DIGARTA are not recorded.
- Documents deleted in Paperless-ngx stay in the done list (with the last snapshot) until the connection is removed.

## Threat model

| Threat | Mitigation |
|---|---|
| Reading another user's history or done tasks (IDOR) | Every query is bound to the signed-in user's connection; unknown connections answer 404. Tested with a second user. |
| Personal data in the history | Field names only; no values, notes, document text or tokens. |
| Wrong "done" from a partial sync | Only complete, non-truncated syncs may close tasks. Tested with a failing sync. |
| Wrong "done" from a failed write | The status changes only after Paperless-ngx confirmed; failures are events with `outcome = failure`. |
| Invented history from the migration | Unknown times stay NULL; only audit events with outcome success and a valid object ID are imported. |
