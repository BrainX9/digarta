# DIGARTA

Self-hosted, multi-user web application that prepares documents for [Paperless-ngx](https://docs.paperless-ngx.com/) with local OCR and AI-assisted metadata suggestions — with a human approval step before anything is sent.

> DIGARTA is an independent project. It is not affiliated with, endorsed by or sponsored by the Paperless-ngx project. "Paperless-ngx" is used only to describe compatibility.

> **Status:** Phase 0 – planning and initialisation. There is no runnable application yet.

## What it does

1. Users upload PDF or EML files via the web UI or a personal API key (`POST /api/v1/documents/upload`, e.g. from Apple Shortcuts).
2. Documents land in the user's personal queue; text is extracted locally (OCR only where needed).
3. The user picks an AI model (local, e.g. Ollama, or an external OpenAI-compatible provider).
4. The AI suggests title, date, correspondent, document type, tags and custom fields based on the metadata that already exists in Paperless-ngx.
5. The user reviews and edits the suggestions manually or via chat.
6. Only after explicit approval is the document transferred to Paperless-ngx; it counts as completed once Paperless-ngx confirms successful consumption.

## Architecture at a glance

Modular monolith, three containers: `db` (PostgreSQL with pgvector), `app` (FastAPI API + React frontend), `worker` (background jobs incl. OCR). Paperless-ngx and Ollama run independently. Details: [ARCHITECTURE.md](ARCHITECTURE.md).

## Quick start (development)

```sh
export DIGARTA_DB_PASSWORD=$(openssl rand -hex 24) DIGARTA_VERSION=dev
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
docker compose -f compose.yaml -f compose.dev.yaml exec app digarta create-user --username admin --admin
```

The web interface is then available at `http://127.0.0.1:8030` (API docs at `/docs`). See [docs/operations/docker.md](docs/operations/docker.md) for production, [backend/README.md](backend/README.md) for backend and [frontend/README.md](frontend/README.md) for frontend development.

## Documentation

| Document | Content |
|---|---|
| [REQUIREMENTS.md](REQUIREMENTS.md) | Functional and non-functional requirements |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Components, modules, document workflow, data model outline |
| [SECURITY.md](SECURITY.md) | Threat model, security controls, vulnerability reporting |
| [TESTING.md](TESTING.md) | Test strategy and quality gates |
| [ROADMAP.md](ROADMAP.md) | Milestones M0–M8 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Branches, commits, pull requests |
| [AGENTS.md](AGENTS.md) / [CLAUDE.md](CLAUDE.md) | Rules for coding agents |
| [docs/adr/](docs/adr/) | Architecture Decision Records |
| [docs/licensing.md](docs/licensing.md) | Dependency licence review |
| [docs/operations/](docs/operations/) | Docker Compose operation, resource measurements |
| [docs/guides/apple-shortcuts.md](docs/guides/apple-shortcuts.md) | Uploading from iPhone and iPad with Apple Shortcuts |
| [docs/guides/invoices.md](docs/guides/invoices.md) | Invoice configuration, invoice field and the invoice page |
| [docs/releasing.md](docs/releasing.md) | Version scheme and release steps |
| [CHANGELOG.md](CHANGELOG.md) | Release history |

## Licence

DIGARTA is licensed under the [GNU Affero General Public License v3.0](LICENSE) (`AGPL-3.0-only`). If you run a modified version as a network service, you must offer its source code to its users. Third-party licences are reviewed in [docs/licensing.md](docs/licensing.md).
