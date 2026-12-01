# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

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
