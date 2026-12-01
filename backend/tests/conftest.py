from collections.abc import Iterator

import pytest

from digarta.core.config import Environment, Settings, get_settings

TEST_DATABASE_URL = "postgresql+psycopg://test:test@localhost:1/test"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        environment=Environment.DEVELOPMENT,
        database_url=TEST_DATABASE_URL,
        log_level="DEBUG",
    )


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
