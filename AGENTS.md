# AGENTS.md

Binding rules for every coding agent (Claude Code, OpenAI Codex, others) and every human contributor working in this repository. Tool-specific notes live in separate files (for example `CLAUDE.md`) and must never contradict this file. If they do, this file wins.

## 1. Project in one paragraph

DIGARTA is a self-hosted, multi-user web application that receives documents (PDF, EML), extracts text locally (OCR), asks a user-selected AI model for Paperless-ngx metadata suggestions, lets the user review and edit them (manually or via chat), and transfers the document to Paperless-ngx **only after explicit user approval**. See `REQUIREMENTS.md` and `ARCHITECTURE.md`.

**Naming:** the product name is `DIGARTA` (display) and `digarta` for technical identifiers (Python package, container image, repository slug). Third-party names such as Paperless-ngx are used only descriptively ("works with Paperless-ngx"); never use their logos or styling, and never imply affiliation.

## 2. Roles

- **Product Owner (PO)**: makes all functional and technical decisions, reviews and merges every pull request.
- **Agent / contributor**: plans, implements, tests, documents and prepares pull requests. Never merges.

## 3. Workflow (mandatory for every task)

1. Analyse the requirement and the current state of the repository.
2. Identify open decisions and risks.
3. Write a concrete implementation plan (files, approach, tests).
4. **Wait for PO approval.** Implement only the approved scope.
5. Add or update automated tests.
6. Run all quality gates and security checks locally (see `TESTING.md`).
7. Update documentation (`CHANGELOG.md` under `Unreleased`, ADRs, affected docs).
8. Prepare a pull request with reproducible test results. Create it only after PO approval.
9. Wait for PO review and merge.

Work in small, independently testable units. One issue per branch and pull request.

## 4. Git rules

- No direct commits to `main`. Use feature branches: `feat/…`, `fix/…`, `docs/…`, `chore/…`, `refactor/…`, `test/…`, `ci/…`.
- Commit only after the PO approves; push only when explicitly instructed.
- Conventional Commits (`feat(ingestion): add upload size limit`).
- No force pushes, no history rewrites on shared branches, no deletion of other people's branches.
- Never merge pull requests. Never bypass, disable or weaken quality gates, tests or security checks to make a build pass.
- Semantic Versioning; releases are tagged `vX.Y.Z` by the PO.

## 5. Language

- Code, identifiers, comments, technical documentation, commit messages, issues and pull requests: **English**.
- Communication with the PO: German.
- User interface: internationalised (German and English planned, see `REQUIREMENTS.md`).

## 6. Architecture guardrails

- Modular monolith with a separate background worker. No microservices.
- Runtime containers: exactly `db`, `app`, `worker` (ADR-0006). Adding a container requires a new ADR and PO approval.
- PostgreSQL is the single source of truth, including the job queue (ADR-0002).
- Business logic lives in domain modules and is testable without FastAPI or the database where possible.
- Document state changes go through the central state machine only (ADR-0003).
- Do not add dependencies without listing them in the plan (name, purpose, licence, maintenance status).
- The project is licensed under AGPL-3.0-only. Every new dependency must be licence-compatible (no GPL-2.0-only, no proprietary or source-available licences) and is added to `docs/licensing.md`.
- Significant decisions are recorded as ADRs in `docs/adr/`.

## 7. Security rules (non-negotiable)

- Files, document contents, e-mails and AI responses are **untrusted input**.
- AI output is validated server-side against a JSON schema and against known Paperless IDs. Document text never controls permissions, tool calls or exports.
- The AI never transfers documents or changes Paperless-ngx without explicit user approval bound to a specific document and metadata revision.
- Every data access is authorised per object and per user. Admins do not automatically see other users' documents.
- API keys are stored only as secure hashes. External credentials (AI providers, Paperless) are stored encrypted; the encryption key is managed separately from the database.
- Outbound URLs (AI providers, Paperless) pass SSRF protection; local services need explicit allowlisting.
- Never commit secrets, `.env` files, production credentials, real or personal documents, personal paths, hostnames, ports, names or e-mail addresses. Screenshots use synthetic data only.
- Tests use synthetic or anonymised documents only.

## 8. Quality

- A test or check counts as passed only if it was actually executed. Report failures and skipped steps honestly.
- Report errors, limitations, technical debt and open risks transparently in the pull request.

## 9. Environments

- All development, tests, code-quality and security checks run on the development VM and in GitHub Actions.
- An independent QA environment exists outside the regular process. It is **not** part of development, CI/CD, pull requests or releases: no dependencies on it, no automatic deployments, no mandatory QA approval, no implementation or fixes there. Findings from independent QA come back as GitHub issues labelled `source:independent-qa`.
- Production runs as Docker Compose on a Synology NAS (x86_64 primary target). Development hardware is arm64, so images are multi-architecture.
- Do not modify or disturb other projects or global system configuration on the development VM. No system-wide package installs without PO approval; use project-local tooling (uv, pnpm) or container images instead.
