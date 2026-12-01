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
uv run alembic downgrade -1                          # revert the last migration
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

## Health endpoints

- `GET /healthz`: liveness, always `200` while the process runs; no dependencies checked.
- `GET /readyz`: readiness, `200` if the database answers within the timeout, otherwise `503 {"status": "unavailable"}`. Error details go to the log only.

## Logging

One JSON object per line on stdout. Access log entries contain `method`, `path`, `status`, `duration_ms` and `request_id` (taken from a valid `X-Request-ID` header or generated, and returned in the response). Request bodies, query strings and other headers are never logged.
