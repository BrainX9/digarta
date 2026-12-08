# DIGARTA backend

FastAPI application and background worker (Python 3.14, managed with [uv](https://docs.astral.sh/uv/)).

## Development

```sh
cd backend
uv sync                                   # create .venv with runtime and dev dependencies
uv run ruff format . && uv run ruff check .
uv run mypy src tests
uv run pytest --cov                       # unit, API and integration tests (integration needs Docker)
uv run pytest -m "not integration"        # without Docker
```

All CI gates (including security scans and the image check) run locally with `scripts/checks.sh all` from the repository root; see [TESTING.md](../TESTING.md#continuous-integration).

Run the API locally against a PostgreSQL database:

```sh
export DIGARTA_DATABASE_URL="postgresql+psycopg://<user>:<password>@<host>:<port>/<database>"
export DIGARTA_ENVIRONMENT=development DIGARTA_ENABLE_API_DOCS=true
uv run uvicorn digarta.main:create_app --factory --port 8030
```

## Database migrations

Migrations live in `migrations/` (Alembic, async engine). The database URL comes from `DIGARTA_DATABASE_URL`; `alembic.ini` contains no credentials.

```sh
uv run alembic upgrade head                          # apply all migrations
uv run alembic downgrade 0001@base                   # revert all app migrations (the queue schema stays)
uv run alembic revision --autogenerate -m "add x"    # new revision from model changes; review it!
```

Rules:

- Every model change needs a migration. `tests/integration/test_migrations.py` fails if models and migrations drift apart, and runs every migration up and down.
- Revision IDs are sequential (`0001`, `0002`, …).
- Mutable domain tables use the `Versioned` mixin (`src/digarta/core/models.py`): concurrent updates raise `StaleDataError` instead of silently overwriting (optimistic locking).
- Audit events are written only through `digarta.audit.service.record_event()`. Details are limited to allowlisted keys with short scalar values, so document content cannot end up in the audit log. The table is append-only: a trigger rejects updates.

## Configuration

All settings are environment variables with the prefix `DIGARTA_` (see `src/digarta/core/config.py` and `../.env.example`).

| Variable | Default | Description |
|---|---|---|
| `DIGARTA_DATABASE_URL` | – (required) | SQLAlchemy URL with the `postgresql+psycopg://` scheme. Treated as a secret. |
| `DIGARTA_ENVIRONMENT` | `production` | `development` or `production` |
| `DIGARTA_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `DIGARTA_TRUSTED_PROXIES` | `[]` | JSON list of networks whose `X-Forwarded-*` headers are trusted (used from #7 on) |
| `DIGARTA_ENABLE_API_DOCS` | `false` | Serve `/docs`, `/redoc` and `/openapi.json` |
| `DIGARTA_READINESS_TIMEOUT_SECONDS` | `2.0` | Timeout of the database check in `/readyz` |
| `DIGARTA_STATIC_DIR` | `static` | Built frontend served by the app (relative to the working directory, `/app/static` in the image); disabled when it has no `index.html` |
| `DIGARTA_SOURCE_URL` | `https://github.com/BrainX9/digarta` | Source code link shown in the UI footer (AGPL-3.0 §13); point it to your own source when you modify DIGARTA |
| `DIGARTA_SESSION_IDLE_MINUTES` | `120` | Session ends after this much inactivity |
| `DIGARTA_SESSION_MAX_HOURS` | `24` | Absolute session lifetime |
| `DIGARTA_COOKIE_SECURE` | `true` | `false` only for local development over plain HTTP (rejected in `production`); cookies then lose the `__Host-` prefix |
| `DIGARTA_LOGIN_MAX_FAILURES_PER_USER` | `5` | Failed logins per username within the window before a temporary lock |
| `DIGARTA_LOGIN_MAX_FAILURES_PER_IP` | `20` | Failed logins per client IP within the window before a temporary lock |
| `DIGARTA_LOGIN_WINDOW_MINUTES` | `15` | Counting window for failed logins |
| `DIGARTA_LOGIN_LOCKOUT_MINUTES` | `15` | Duration of a lock |
| `DIGARTA_API_KEYS_MAX_PER_USER` | `25` | Active (not revoked, not expired) API keys per user |
| `DIGARTA_DATA_DIR` | `/data` | File storage for originals, derived files and in-flight writes; must be writable by the app user |
| `DIGARTA_STORAGE_MIN_FREE_MB` | `1024` | Writes are refused below this much free space on the data volume |
| `DIGARTA_UPLOAD_MAX_MB` | `100` | Maximum size of one uploaded file |
| `DIGARTA_UPLOAD_RATE_LIMIT` | `60` | Upload attempts per user and window (rejected ones count too) |
| `DIGARTA_UPLOAD_RATE_WINDOW_MINUTES` | `10` | Window for the upload rate limit |
| `DIGARTA_OCR_CONCURRENCY` | `1` | Documents processed at the same time (OCR is CPU- and memory-heavy) |
| `DIGARTA_OCR_LANGUAGES` | `deu+eng` | Tesseract languages; only models installed in the image work |
| `DIGARTA_OCR_TIMEOUT_SECONDS` | `600` | Wall-clock and CPU limit of one extraction subprocess |
| `DIGARTA_OCR_MEMORY_MB` | `768` | Address-space limit of the extraction subprocess and each Tesseract child |
| `DIGARTA_OCR_MAX_PROCESSES` | `256` | Process limit of the extraction subprocess (`RLIMIT_NPROC`) |
| `DIGARTA_OCR_MAX_PAGES` | `500` | Larger PDFs fail with `too_many_pages` |
| `DIGARTA_BODY_FONT` | `/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf` | TrueType font for the generated e-mail body PDF; without it, characters outside Latin-1 become `?` |
| `DIGARTA_SECRET_KEY_FILE` | – | File with the Base64 master key for stored Paperless-ngx tokens (create it with `digarta generate-key`). Without it, tokens cannot be stored; a configured but unreadable or malformed file stops `serve` and `worker` |
| `DIGARTA_OUTBOUND_ALLOWED_PRIVATE` | – | Comma-separated host names, IP addresses or CIDR networks in the private network that DIGARTA may connect to (for example `paperless,192.168.1.0/24`). Loopback, link-local and metadata addresses stay blocked |
| `DIGARTA_OUTBOUND_TIMEOUT_SECONDS` | `15` | Overall deadline of one outbound request (connecting takes at most 5 s) |
| `DIGARTA_PAPERLESS_CHECK_RATE_LIMIT` | `10` | Paperless-ngx token checks (save or check) per user and window |
| `DIGARTA_PAPERLESS_CHECK_RATE_WINDOW_MINUTES` | `10` | Window for the token check limit |
| `DIGARTA_PAPERLESS_METADATA_MAX_AGE_MINUTES` | `360` | Metadata caches older than this are refreshed by the worker (15 to 10080) |
| `DIGARTA_LISTEN_HOST` / `DIGARTA_LISTEN_PORT` | `0.0.0.0` / `8000` | Bind address of `digarta serve` inside the container |
| `DIGARTA_AUTO_MIGRATE` | `true` | `digarta serve` applies migrations before starting |
| `DIGARTA_WORKER_CONCURRENCY` | `2` | Parallel jobs for the `ai`, `export` and `maintenance` queues (OCR always runs one at a time) |
| `DIGARTA_JOB_RETENTION_DAYS` | `7` | Finished jobs are deleted after this many days |

## Authentication

Session-based (ADR-0004): `POST /api/v1/auth/login`, `POST /api/v1/auth/logout`, `GET /api/v1/auth/me`. After login, the frontend reads the CSRF cookie (`__Host-digarta_csrf`, or `digarta_csrf` with insecure cookies) and sends its value in the `X-CSRF-Token` header with every POST, PUT, PATCH and DELETE request.

Protected endpoints use the `CurrentPrincipal` or `AdminPrincipal` dependency (`digarta.auth.dependencies`). Object access goes through `digarta.auth.permissions.ensure_owner()`, which has no admin bypass.

### Creating the first administrator

There is no default account and no default password. Create the first admin with the CLI (inside the `app` container once the Docker setup from #10 exists):

```sh
uv run digarta create-user --username <name> --admin            # prompts for the password twice
printf '%s\n' "$PASSWORD" | uv run digarta create-user --username <name> --password-stdin
```

Passwords need 12 to 256 characters.

## E-mails and attachments

An uploaded e-mail (`.eml`) becomes one document: its body, rendered as a PDF with From, To, Cc, Date and Subject at the top (ADR-0010). Forwarded messages are appended to the body. Once the e-mail is processed:

- `GET /api/v1/documents/{id}/attachments` lists its attachments (position, display name, type, size, `supported`, `child_document_id`).
- `POST /api/v1/documents/{id}/attachments/{position}/import` (session and CSRF) takes a PDF attachment over as a separate document. The new document has `parent_id` set to the e-mail and `source: email`, and its processing starts at once (202). Conflicts answer 409 with `detail` `not_ready`, `unsupported`, `unavailable`, `already_imported` or `duplicate` (with `document_id`).

## Retrying failed documents

`POST /api/v1/documents/{id}/retry` (session and CSRF, owner only) returns a `FAILED` document to the entry state of its failed stage and enqueues the work again (202). Document responses carry `attempt` and `retryable`. Answers:

- 409 with `detail` `not_failed`, `not_retryable` (the file itself is the problem) or `conflict`. AI failures return to `READY_FOR_ANALYSIS`; export failures go through `RECONCILING`;
- 429 when the user's upload rate limit is exhausted; retries count against it.

## Metadata revisions and approval

The owner edits a document's Paperless-ngx metadata in revisions (ADR-0003, #28). Session and CSRF only; foreign documents answer 404.

- `GET /api/v1/documents/{id}/revisions`: all revisions, newest first.
- `POST /api/v1/documents/{id}/revisions` with `{"base_revision": n, "content": {...}}`: content has `instance_id`, `title` (1–128), `created`, `correspondent`, `document_type`, `tags` (≤ 100), `archive_serial_number` and `custom_fields` (≤ 50, `{"field": id, "value": ...}`). 201 with the new revision, or 200 if nothing changed. 422 `invalid_metadata` with `errors` (field path and code). 409 `wrong_state`, `revision_outdated`, `not_connected`, `metadata_unavailable`, `too_many_revisions` or `conflict`.
- `POST /api/v1/documents/{id}/approval` with `{"revision": n}`: approves exactly the current revision. 409 also for `metadata_changed` (with `errors`) and `original_modified`.
- `DELETE /api/v1/documents/{id}/approval`: withdraws the approval.
- Document responses carry `revision`, `approved_revision` and `approved_at`.

## AI providers

Admins manage AI providers and models (ADR-0008, #31); session and CSRF only.

- `GET/POST /api/v1/admin/ai-providers`, `PATCH/DELETE …/{id}`: name, `kind` (`openai_compatible` with a base URL ending in `/v1`, or `ollama`), `base_url`, `external`, `enabled`, and an optional `api_key` (write-only; responses carry `has_api_key`; `clear_api_key` removes it). A public URL makes the provider external. Responses after create/update carry `target_status`. 409 `name_taken`, 422 `invalid_url`, 503 `encryption_unavailable`.
- `POST …/{id}/discover` lists the provider's models (with context size where reported) and whether they are already added. It counts against the outbound check limit (429). Provider errors answer 409 (`key_rejected`, `model_not_found`, `target_blocked`, …) or 502 (`unreachable`, `timeout`, `invalid_response`, `rate_limited`).
- `POST …/{id}/models`, `PATCH/DELETE …/models/{model_id}`: `name`, `display_name`, `enabled`, `structured_output` (`json_schema` or `json_object`), `context_tokens`, `max_output_tokens` (below the context size), `timeout_seconds`. 409 `model_exists`, 422 `invalid_limits`.
- `GET /api/v1/ai/models` (every user): enabled models of enabled providers with `provider_name` and `external`.

## AI suggestions

`POST /api/v1/documents/{id}/suggestions` with `{"model_id": "…", "instance_id": "…"}` (owner, session and CSRF; `instance_id` only with several connections) starts a suggestion (202, state `AI_PROCESSING`); it counts against the upload rate limit (429). 409 `wrong_state`, `model_unavailable`, `instance_required`, `not_connected`, `metadata_unavailable` or `conflict`. The worker job `suggest_metadata` (queue `ai`) stores the valid parts as a revision with `source: ai`, `model_id` and a `report` of dropped parts; the document is then `REVIEW_REQUIRED`. Provider errors set `FAILED` (stage `ai`; `ai_unavailable`, `ai_timeout`, `ai_rejected`, `ai_invalid_output`, `ai_output_truncated`), and a retry returns to `READY_FOR_ANALYSIS`.

## Invoices (ADR-0013)

- Admins: `GET/PUT /api/v1/admin/paperless-instances/{id}/invoice-settings` and `POST …/fields/{paid|payment_method|amount|paid_on|due_on|task}` (creates the field with the admin's own connection; `field_exists` if a field of that name exists).
- Users:
  - `GET /api/v1/invoices` (filters `paid`, `correspondent`, `document_type`, `instance`) and `POST /api/v1/invoices/sync` (worker job `sync_invoices`; `sync_stale_invoices` every 15 min);
  - `GET/PUT /api/v1/invoices/{instance}/{paperless_id}`: load live, then save with the `modified` value; 409 `conflict` if Paperless-ngx changed the document meanwhile.
- Everything goes through the user's own connection; only an explicit save writes to Paperless-ngx.

## Tasks (ADR-0015)

- `GET /api/v1/tasks` (`show_invoices`, `correspondent`, `document_type`, `instance`, `sort`, `page`, `page_size`): documents with the task field true and, if wanted, open invoices, each once, with `kind` `task`, `invoice` or `both`. Synced by `POST /api/v1/invoices/sync`.
- `PUT /api/v1/tasks/view` stores `show_invoices` for the user.
- `POST /api/v1/tasks/{instance}/{paperless_id}/complete` sets only the task field to false (409 `not_configured` or a Paperless-ngx code; nothing changes then).
- `GET /api/v1/paperless/instances/{id}/metadata` names the instance's `task_field` when the user's token sees it; the editor shows it as a checkbox.
- AI suggestions and the chat describe the task field and ask for a `task_reason`; when the answer sets it to true, the report gets `{"field": "task", "code": "task", "reason": …}`.

## Retention

The hourly job `purge_expired_documents` deletes the content of documents that have been `COMPLETED` or `DISCARDED` for `DIGARTA_RETENTION_DAYS` (default 30; FR-54). It removes the files, extracted text, chat, revisions, approvals (with their export attempts), e-mail attachment rows and the file name, sets `purged_at` and writes `document.purge` to the audit log. The minimal record stays for duplicate detection. `DocumentInfo.purged` is then true, and the preview answers 410. Revisions and approvals stay append-only otherwise; only this job's transaction may delete them (`SET LOCAL digarta.purge`, migration 0018).

## New correspondents (ADR-0016)

- Suggestions and the chat may answer `new_correspondent` (a name). The same name (case and spacing aside) sets the existing correspondent; otherwise the report gets `{"field": "correspondent", "code": "new_correspondent", "name": …, "candidates": [ids]}`.
- `POST /api/v1/documents/{id}/correspondents` (`name`, `base_revision`; session and CSRF only, owner only) looks the name up in Paperless-ngx, creates it with the user's token if needed (`matching_algorithm: 0`, advisory lock, re-check after a timeout), caches it and saves a new revision. 409 `created_not_applied` with `correspondent` when only the creation succeeded.

## Metadata chat

- `GET /api/v1/documents/{id}/chat`: the history (owner only).
- `POST /api/v1/documents/{id}/chat` with `{"model_id", "message", "instance_id"?}`: the answer streams as `text/event-stream` (`message`, `delta` with `{"text"}`, then `done` with the stored answer or `error` with `{"code"}`).
  - Allowed in READY_FOR_ANALYSIS and REVIEW_REQUIRED; the state does not change.
  - 409: `chat_busy`, `too_many_messages`, `wrong_state`, `model_unavailable`, `external_disabled`, `instance_required`, `not_connected` or `metadata_unavailable`.
  - 429 when the upload rate limit is reached.
- `POST /api/v1/documents/{id}/chat/{message_id}/apply`: turns the answer's `proposal` into a revision with source `chat`. 409: `no_proposal`, `already_applied`, `outdated`, revision conflicts or `invalid_metadata`.
- Behind a reverse proxy, make sure responses are not buffered. DIGARTA sends `X-Accel-Buffering: no` and `Cache-Control: no-store`.

## External AI controls

- `GET/PUT /api/v1/admin/settings/ai` (admins, session and CSRF) with `{"external_enabled": bool}`: the kill switch for external AI providers. While it is off, external models disappear from `GET /api/v1/ai/models`, starting one answers 409 `external_disabled`, and waiting suggestions send nothing (FAILED `ai_unavailable`).
- Every AI call is audited as `ai.call` (provider, model, `external`, error code, token counts; never content). Revisions carry `ai_external`.

## Transfer to Paperless-ngx

`POST /api/v1/documents/{id}/export` (owner, session and CSRF) starts the transfer of an approved document (202, state `EXPORTING`). 409 `wrong_state` or `not_connected`; 503 `encryption_unavailable`. The worker job `export_document` (queue `export`) uploads exactly the approved revision, follows the Paperless-ngx task and reconciles unclear outcomes by task and checksum before any new upload (ADR-0007). Document responses carry `paperless_document_id` and `export_result` (`created`, `already_present`, `found_by_checksum`). Export error codes: `paperless_rejected`, `paperless_unavailable`, `paperless_consumption_failed`, `export_stalled`, `not_connected`, `token_unreadable`, `original_modified`; all but the last are retryable through `POST …/retry` (which reconciles first).

## Paperless-ngx connections

Admins manage instances, and every user stores their own API token per instance (ADR-0011). Paperless-ngx 3.0 or newer is required; DIGARTA speaks API version 10. All endpoints need a web session (CSRF for changes); API keys are not accepted.

- `GET/POST /api/v1/admin/paperless-instances`, `PATCH/DELETE /api/v1/admin/paperless-instances/{id}` (admins only): name and base URL. Create and update responses carry `target_status`: `ok`, or why DIGARTA cannot contact the URL yet (`target_blocked`, `https_required`, `unresolvable`); the instance is saved either way. A new URL resets the last check of every connection; deleting an instance removes all connections to it. 409 `name_taken`, 422 `invalid_url`.
- `GET /api/v1/paperless/instances`: all instances with the user's own connection (Paperless user name, version, last check and error code) and `encryption_available`.
- `PUT /api/v1/paperless/instances/{id}/connection` with `{"token": "…"}`: checks the token with `GET /api/profile/` (validity, version) and stores it encrypted only if the check works. The Paperless user name comes from `GET /api/ui_settings/` and stays empty if the user lacks the "view UI settings" permission. 409 `token_rejected`, `unsupported_version`, `target_blocked`, `https_required` or `invalid_url`; 502 `unresolvable`, `unreachable`, `timeout`, `tls_error` or `invalid_response`; 503 `encryption_unavailable`; 429 with `Retry-After`.
- `POST …/connection/check` checks the stored token again and records the result in `last_error` (200 either way; `token_unreadable` if the key changed). `DELETE …/connection` removes it.

- `GET /api/v1/paperless/instances/{id}/metadata`: the user's cached correspondents, document types, tags (color, inbox flag, parent) and custom fields (data type, select options), sorted by name, with the cache status. Connection responses carry `metadata` with `refreshed_at`, `error`, `refreshing` and counts.
- `POST …/metadata/refresh` (202) enqueues a refresh; it counts against the token check limit (429) and needs the key file (503).

The token never appears in a response, log or audit event. Outbound requests go through `digarta.outbound`: the target is checked after DNS resolution, the request is sent to the checked address with the original Host header and TLS name, redirects are not followed, proxy variables are ignored, and responses are limited in size.

## Uploading documents

`POST /api/v1/documents/upload` takes `multipart/form-data` with exactly one field `file` (a PDF or an e-mail message, detected from the content). Authenticate with a personal API key (created on the "API keys" page) or a web session with CSRF token:

```sh
curl --fail-with-body -H "Authorization: Bearer $DIGARTA_API_KEY" \
     -F "file=@scan.pdf" https://digarta.example.org/api/v1/documents/upload
```

| Status | Meaning |
|---|---|
| 201 | Stored as a new document. `Location: /api/v1/documents/{id}`; body below with `duplicate: false` |
| 200 | You already uploaded this exact file: nothing new is created, no processing starts again. Body below with the existing document and `duplicate: true` |
| 400 | Not a multipart body with exactly one `file` field |
| 401 / 403 | Missing or invalid key; session without CSRF token |
| 413 | Larger than `DIGARTA_UPLOAD_MAX_MB` |
| 415 | Neither a PDF nor an e-mail message |
| 429 | Too many uploads; retry after `Retry-After` seconds |
| 507 | Not enough free space on the data volume |

201 and 200 both confirm that the file is stored durably in DIGARTA (written and synced to disk, document and processing job committed together). They do not mean that text recognition, the AI suggestion or the transfer to Paperless-ngx are done; `state` shows the processing state. Repeating an upload after a timeout or a lost connection is therefore always safe.

```json
{
  "id": "0190a000-0000-7000-8000-000000000042",
  "duplicate": false,
  "state": "OCR_PENDING",
  "kind": "pdf",
  "filename": "scan.pdf",
  "size_bytes": 182344,
  "sha256": "…",
  "privacy_class": 1,
  "created_at": "2026-12-08T09:00:00Z",
  "document_url": "https://digarta.example.org/documents/0190a000-0000-7000-8000-000000000042"
}
```

`document_url` is built from the address the client used; behind a reverse proxy, set `DIGARTA_TRUSTED_PROXIES` so that `X-Forwarded-Proto` and `X-Forwarded-Host` count. Duplicates are detected per user only; a purged document (after the retention period) is no duplicate. Validation errors (422) never echo the submitted values.

**Changed in 0.8.0** (ADR-0022): new uploads answered 202 and duplicates 409 `{"detail": "duplicate", "document_id": …}` before. Clients that check for exactly 202 or 409 must accept 201 and 200; the body keeps all earlier fields.

For iPhone and iPad, see the step-by-step guide [Uploading from Apple Shortcuts](../docs/guides/apple-shortcuts.md); for scan apps such as ScanPush, see [Sending documents from scan apps](../docs/guides/scan-apps.md).

## Background jobs

PostgreSQL is the job queue (Procrastinate, ADR-0002). Start the worker with:

```sh
uv run digarta worker          # stops gracefully on SIGTERM/SIGINT
```

The worker process runs two loops:

- `ocr`: one job at a time, to bound CPU and memory use.
- `ai`, `export` and `maintenance`: up to `DIGARTA_WORKER_CONCURRENCY` jobs at a time.

The worker is woken by LISTEN/NOTIFY and does not poll continuously. Polling every 30 s and a heartbeat every 10 s are only a safety net. Measured idle use on the arm64 development VM (2026-12-01): about 0.5 % of one core and about 92 MiB RSS.

Periodic maintenance tasks (`src/digarta/jobs/maintenance.py`):

| Task | Schedule | Purpose |
|---|---|---|
| `refresh_stale_paperless_metadata` | every 15 min | enqueue `refresh_paperless_metadata` (queue `export`) for caches older than `DIGARTA_PAPERLESS_METADATA_MAX_AGE_MINUTES`; no retries, the next run tries again |
| `cleanup_auth_state` | every 15 min | delete expired sessions and stale login, upload and token check throttling rows (5 attempts, backoff 2/4/8/16 s, 60 s timeout) |
| `recover_stalled_jobs` | every 5 min | re-queue jobs of workers that died without a heartbeat for 60 s (basis of the reconciler) |
| `remove_old_jobs` | daily 03:17 | delete finished jobs older than `DIGARTA_JOB_RETENTION_DAYS` |

Rules for tasks:

- **At-least-once delivery.** A job can run again after a crash, so every task must be idempotent and check the current state before acting (ADR-0003).
- **Always set a time limit.** Procrastinate has no hard timeout; decorate tasks with `@with_timeout(seconds)` (`digarta.jobs.timeouts`).
- **Enqueue together with the state change.** `defer_in_transaction(session, task, ...)` (`digarta.jobs.enqueue`) inserts the job in the caller's transaction, so a rollback removes it too.
- Use `queueing_lock` to prevent duplicate jobs for the same object, and `lock` to serialise jobs for the same object.
- Procrastinate's `RetryStrategy(max_attempts=n)` counts **retries**: `n` retries means `n + 1` attempts.
- If the database becomes unreachable, the worker exits with code 1 after about 30 s, and the container restart policy (#10) starts it again.

Procrastinate's schema is managed by its own Alembic revisions (`version_locations` in `alembic.ini`), joined to the app history by the merge revision `0003`. These revisions cannot be downgraded. After upgrading Procrastinate, run `uv run alembic merge heads` if `tests/integration/test_migrations.py::test_single_head` fails.

## Health endpoints

- `GET /healthz`: liveness, always `200` while the process runs; no dependencies checked.
- `GET /readyz`: readiness, `200` if the database answers within the timeout, otherwise `503 {"status": "unavailable"}`. Error details go to the log only.

## Logging

One JSON object per line on stdout. Access log entries contain `method`, `path`, `status`, `duration_ms` and `request_id` (taken from a valid `X-Request-ID` header or generated, and returned in the response). Request bodies, query strings and other headers are never logged.
