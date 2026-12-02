from collections.abc import Iterator
from pathlib import Path

import pytest
from argon2 import PasswordHasher

from digarta.auth import passwords
from digarta.core.config import Environment, Settings, get_settings
from digarta.storage.layout import StorageLayout

TEST_DATABASE_URL = "postgresql+psycopg://test:test@localhost:1/test"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        environment=Environment.DEVELOPMENT,
        database_url=TEST_DATABASE_URL,
        log_level="DEBUG",
    )


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fresh, prepared storage directory per test (also inherited by worker subprocesses)."""
    path = tmp_path / "data"
    StorageLayout(path).ensure()
    monkeypatch.setenv("DIGARTA_DATA_DIR", str(path))
    # RLIMIT_NPROC counts all processes of the user; on a developer machine that can exceed the
    # container default, so the sandbox keeps the existing hard limit (it only ever tightens).
    monkeypatch.setenv("DIGARTA_OCR_MAX_PROCESSES", "65536")
    return path


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


FAST_HASHER = PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)


@pytest.fixture(autouse=True)
def fast_password_hashing(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Cheap Argon2id parameters for tests; production defaults are tested separately."""
    monkeypatch.setattr(passwords, "_hasher", FAST_HASHER)
    passwords._dummy_hash.cache_clear()
    yield
    passwords._dummy_hash.cache_clear()
