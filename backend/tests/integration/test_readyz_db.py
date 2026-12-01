"""Readiness against a real PostgreSQL in the pinned production image."""

import pytest
from fastapi.testclient import TestClient

from digarta.core.config import Environment, Settings
from digarta.main import create_app

pytestmark = pytest.mark.integration


def test_readyz_ok_with_real_database(database_url: str) -> None:
    settings = Settings(environment=Environment.DEVELOPMENT, database_url=database_url)
    with TestClient(create_app(settings)) as client:
        assert client.get("/readyz").status_code == 200
