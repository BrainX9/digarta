# Architecture

Status: target architecture, Phase 0. Decisions are recorded in [docs/adr/](docs/adr/).

## 1. Context

```
            ┌────────────────┐   HTTPS   ┌──────────────────────┐
 Browser ──►│ NAS reverse    │──────────►│       DIGARTA        │
 Shortcuts ►│ proxy (TLS)    │           │  (3 containers)      │
            └────────────────┘           └──────┬───────┬───────┘
                                                │       │
                                  REST API      │       │  OpenAI-compatible / Ollama API
                                                ▼       ▼
                                      ┌──────────────┐ ┌──────────────────┐
                                      │ Paperless-ngx│ │ AI providers     │
                                      │ (external)   │ │ local / external │
                                      └──────────────┘ └──────────────────┘
```

Paperless-ngx and Ollama are operated independently and are not part of this stack.

## 2. Containers (ADR-0006)

| Container | Image | Responsibility |
|---|---|---|
| `db` | `pgvector/pgvector` | PostgreSQL: users, documents, states, text, revisions, chat, job queue, audit log; later embeddings |
| `app` | project image | FastAPI (uvicorn): REST API under `/api/v1`, serves the built React frontend, security headers, sessions |
| `worker` | project image (other command) | Procrastinate worker: text extraction, OCR (sandboxed subprocess), AI calls, Paperless export and task tracking, reconciliation, retention |

Volumes: `db` (PostgreSQL) and `data` (mounted at `/data` in `app` and `worker`; #16) with three subdirectories:

- `originals/<xx>/<document-id>.<pdf|eml>`: write-once (published with `link`, which fails if the target exists), mode 0440;
- `derived/<xx>/<document-id>/<name>`: processing results, replaced atomically;
- `tmp/`: in-flight writes, on the same filesystem so publishing is atomic; leftovers older than 24 h are removed hourly.

`<xx>` are the last two hex digits of the document UUID. Paths are built only from UUIDs and allowlisted names and never pass through symbolic links. TLS is terminated by the NAS reverse proxy.

## 3. Technology

| Area | Choice |
|---|---|
| Frontend | React, TypeScript, Vite, Tailwind CSS, shadcn/ui, TanStack Query, React Router, React Hook Form, Zod, i18next, PDF.js |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy, Alembic, OpenAPI → generated TypeScript types (`openapi-typescript`) used with `openapi-fetch`; CI rejects an outdated client |
| Jobs | Procrastinate on PostgreSQL (ADR-0002) |
| Processing | pypdf, OCRmyPDF, Tesseract (deu, eng), Python `email`; Docling optional later |
| AI | Own provider abstraction; OpenAI-compatible, Ollama, native adapters if needed; LiteLLM optional as a library (ADR-0008) |
| Infrastructure | Docker, Docker Compose, GitHub Actions, GHCR, multi-arch images |

Concrete versions are verified and pinned in milestone M1.

## 4. Backend modules

```
backend/src/digarta/
  core/        configuration, database, crypto, security primitives, logging
  storage/     server-generated file paths, write-once originals, hashing, deletion
  auth/        sessions, CSRF, password hashing, OIDC-ready interface
  users/       users, roles, API keys
  ingestion/   upload endpoints, validation, storage
  processing/  restricted subprocess for untrusted files: PDF text and OCR (#21), e-mail parsing and body PDF (#22)
  documents/   document state machine (pure transition function), state changes, processing jobs, reconciler
  jobs/        job queue app, worker, enqueueing in the caller's transaction, maintenance jobs
  ai/          provider abstraction, adapters, prompts, output schemas
  paperless/   API client, metadata cache, export, task tracking
  review/      metadata revisions, chat, approval
  audit/       audit log
  admin/       system configuration
  api/         FastAPI routers (v1) and dependencies
```

Rules: modules communicate through explicit service interfaces; routers contain no business logic; every repository function that returns user data takes the acting user and enforces ownership.

## 5. Document workflow (ADR-0003)

```
RECEIVED → OCR_PENDING → OCR_PROCESSING → READY_FOR_ANALYSIS → AI_PROCESSING → REVIEW_REQUIRED
   → APPROVED → EXPORTING → EXPORT_VERIFYING → COMPLETED

Side states: FAILED (with failed_stage), RECONCILING (export state unclear), DISCARDED (by user)
```

Implemented in #20 (`digarta.documents`):

- `transition()` in `documents/state.py` is the only validation of state changes, and `change_state()` in `documents/service.py` is the only way to persist one.
- An upload creates the document and moves it from `RECEIVED` to `OCR_PENDING` in one transaction, together with its `process_document` job.
- The job moves the document from `OCR_PENDING` to `OCR_PROCESSING` and then to `READY_FOR_ANALYSIS`. Text extraction (#21) and e-mail processing (#22) plug into this step.
- The reconciler re-enqueues lost jobs and fails interrupted processing.

Key rules:

- Manual metadata entry may go from `READY_FOR_ANALYSIS` directly to `REVIEW_REQUIRED` (no AI required).
- Every metadata change creates a new revision; approval references `(document hash, revision id, user)`. A change after approval returns the document to `REVIEW_REQUIRED`.
- `COMPLETED` only after Paperless-ngx reports successful consumption.
- Retry from `FAILED` returns to the entry state of the failed stage; export retries always go through `RECONCILING`, never directly to `EXPORTING`.
- State changes are performed by one pure transition function and persisted with optimistic locking.
- Deleting a document (FR-56, `documents/deletion.py`) is not a state change: the row is removed with everything that cascades from it, outside a running export. Jobs that find no document stop quietly; the processing job removes derived files written meanwhile.

## 6. Data model outline

Core tables (indicative): `users`, `sessions`, `api_keys`, `documents`, `document_files`, `document_texts` (per page), `metadata_revisions`, `approvals`, `chat_messages`, `ai_providers`, `ai_models`, `paperless_instances`, `paperless_connections`, `paperless_metadata_cache`, `exports`, `audit_log`, plus the Procrastinate schema.

Implemented so far (#6):

- `users`: roles are stored in the `role` column (`user` or `admin`, enforced by a CHECK constraint) instead of a separate roles table (FR-03, ADR-0004).
- `audit_log`: append-only, enforced by a trigger. The only permitted change is clearing `actor_user_id` when a user is deleted. Details are restricted to allowlisted scalar keys and at most 4 KB. It never stores document content.
- `documents` (#14, #20): state change time and, while `FAILED`, the failed stage and an error code (#20). Owner (`RESTRICT`, so a user with documents cannot be deleted silently), kind (`pdf`/`eml`), state (CHECK over all ADR-0003 states), display-only original file name, SHA-256 (unique per owner), size, source (`web`/`api`). `upload_throttle` holds one fixed-window counter per user.
- Primary keys are UUIDv7. Mutable tables carry a `version` column for optimistic locking.

Prepared for RAG (ADR-0009): `embedding_models`, `document_chunks`, `chunk_embeddings` — not created before milestone M8.

## 7. Cross-cutting concerns

- **Security:** see [SECURITY.md](SECURITY.md).
- **Configuration:** environment variables with the prefix `DIGARTA_` for bootstrap (database URL, encryption key file); everything else in admin settings. Variables are listed in [backend/README.md](backend/README.md#configuration) and `.env.example`.
- **Observability:** JSON logs without document content, `/healthz`, `/readyz`, job state visible in the UI.
- **Internationalisation:** UI strings externalised from the start.
