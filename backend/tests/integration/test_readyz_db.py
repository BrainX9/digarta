"""Readiness against a real PostgreSQL in the pinned production image (Testcontainers)."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from digarta.core.config import Environment, Settings
from digarta.main import create_app

pytestmark = pytest.mark.integration

# Keep in sync with docs/licensing.md (runtimes and base images).
POSTGRES_IMAGE = (
    "pgvector/pgvector:0.8.7-pg18-trixie"
    "@sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa"
)


@pytest.fixture(scope="module")
def postgres() -> Iterator[PostgresContainer]:
    with PostgresContainer(POSTGRES_IMAGE, driver="psycopg") as container:
        yield container


def test_readyz_ok_with_real_database(postgres: PostgresContainer) -> None:
    settings = Settings(
        environment=Environment.DEVELOPMENT,
        database_url=postgres.get_connection_url(),
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/readyz").status_code == 200
