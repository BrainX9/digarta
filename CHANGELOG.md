# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Project documentation skeleton: README, requirements, architecture, security, testing, roadmap, contributing guide, agent rules.
- Architecture Decision Records ADR-0001 to ADR-0009.
- Dependency licence review (`docs/licensing.md`).
- Licence: AGPL-3.0-only.
- Repository hygiene: `.gitignore`, `.dockerignore`, `.editorconfig`, Gitleaks configuration, issue and pull request templates, Claude Code project permissions.

#### Backend

- Backend skeleton (`backend/`, uv, Python 3.14): FastAPI application factory, validated settings (`DIGARTA_*`, secrets masked, inputs hidden in validation errors), JSON logging without bodies, query strings or HTTP client URLs, request IDs, `/healthz` and `/readyz` (#5).
