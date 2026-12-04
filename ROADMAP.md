# Roadmap

Each milestone is delivered in small pull requests. Acceptance criteria (AC) are refined in the corresponding GitHub issues.

## M0 – Planning and Initialization
- Repository bootstrap and documentation skeleton — AC: docs present, Gitleaks clean.
- ADR-0001 to ADR-0009 — AC: accepted by the Product Owner.

## M1 – Foundation
- Verify and pin dependency versions — AC: version table with licence, support and CVE status.
- Backend skeleton (FastAPI, settings, health, structured logging) — AC: `/healthz`, `/readyz`, tests green.
- Database and Alembic, base models (users, roles, audit log) on `pgvector/pgvector` — AC: migrations up/down in Testcontainers.
- Authentication (local users, sessions, CSRF, login rate limiting, roles) — AC: login/logout/lockout and cookie flags tested.
- Frontend skeleton (Vite, Tailwind, shadcn/ui, TanStack Query, i18n, login) and generated API client — AC: CI verifies the client is up to date.
- Job queue foundation (Procrastinate) — AC: job survives worker restart, no duplicate execution.
- Docker: one multi-stage image, Compose with exactly three services, health checks, limits — AC: stack starts on arm64; image size and idle RAM measured.
- CI quality gates — AC: all gates blocking on pull requests.
- Release workflow (native multi-arch build, GHCR, SBOM, provenance) — AC: amd64 + arm64 image published from a tag.

## M2 – Document Ingestion
- Personal API keys — AC: plaintext never stored, revoked key → 401.
- `POST /api/v1/documents/upload` — AC: size limit, magic bytes, rate limit, per-user dedupe, 202 with document ID.
- Web upload and personal queue — AC: IDOR tests incl. admin.
- Storage layout — AC: path traversal tests, originals unchanged.
- Apple Shortcuts guide — AC: documented with a synthetic example.

## M3 – Document Processing and OCR
- State machine, transactional job enqueueing, reconciler — AC: all transitions tested; worker kill test without duplicate processing.
- Text extraction and OCR (per-page decision, deu+eng, sandboxed) — AC: mixed PDF correct, original hash unchanged, limits enforced, text stored per page.
- EML processing — AC: according to decision, HTML sanitised.
- PDF preview — AC: authenticated, CSP, XSS fixture harmless.
- Retry of failed steps — AC: correct entry state.

## M4 – Paperless-ngx Integration (without AI)
- Instance and connection configuration, encrypted tokens, SSRF protection.
- Metadata cache.
- Manual metadata form, revisions and approval — AC: approval bound to revision.
- Export, task tracking and reconciliation — AC: `COMPLETED` only after Paperless success; no duplicate upload after simulated interruption.

## M5 – AI Provider Integration
- Provider abstraction (OpenAI-compatible, Ollama), capability detection, token and timeout limits.
- Structured output with schema and ID validation.
- Local/external labelling, admin kill switch, audit.
- Prompt injection test corpus.

## M6 – Interactive Review and Approval
- Streaming chat that creates new metadata revisions — AC: chat can never export.
- Diff view and approval dialog — AC: Playwright end-to-end flow upload → export.

## M7 – Production Readiness
- Synology deployment guide (x86_64), resource measurement, backup and restore with restore test, retention jobs, ZAP baseline, security review, update procedure, v1.0.0.

## M8 – Advanced Features (not yet planned)
Rule-based automation, further formats, notifications, RAG (see ADR-0009), Synology SSO / OIDC. The invoice overview moved to 0.2.0 (ADR-0013).

## Open decisions

| # | Decision | Needed before | Proposal |
|---|---|---|---|
| 1 | Repository visibility and branch protection | M0 | **Decided:** public repository, `main` protected by ruleset |
| 2 | Installed RAM of the production NAS | M1 limits / M7 | **Decided:** 16 GB available; resource efficiency remains a goal (NFR-03) |
| 3 | Paperless connection model | M4 | **Decided** (#25, ADR-0011): instances configured by admin, per-user token; private targets allowed only through an environment allowlist |
| 4 | Management of external AI credentials | M5 | **Decided** (#30, ADR-0008): central by admin, encrypted per provider; all users choose among enabled models |
| 5 | EML and attachments | M3 | **Decided** (#18, ADR-0010): body always one document, PDF attachments selectable as child documents |
| 6 | Retention and deletion | M3 / M7 | **Decided** (#19): content deleted 30 days after completion or discarding (admin-configurable 0–365); minimal record and audit log kept |
| 7 | UI languages | M1 | German and English |
| 8 | SSO timing | M8 | OIDC-ready from M1, integration later |
| 9 | Licence | before any publication | **Decided:** AGPL-3.0-only; all planned dependencies are compatible, see `docs/licensing.md` |
| 10 | Backup and recovery concept | M7 | `pg_dump` + volume backup, tested restore |
| 11 | RAG sources and embedding model | M8 | Own documents first, local embedding model |
| 12 | Concrete dependency versions | M1 | Verified and pinned in M1 |
