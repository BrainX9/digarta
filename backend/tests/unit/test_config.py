import pytest
from pydantic import ValidationError

from digarta.core.config import Environment, Settings, get_settings

URL = "postgresql+psycopg://user:s3cret@db/digarta"


def test_reads_environment_with_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIGARTA_DATABASE_URL", URL)
    monkeypatch.setenv("DIGARTA_LOG_LEVEL", "debug")
    monkeypatch.setenv("DIGARTA_TRUSTED_PROXIES", '["172.16.0.0/12"]')
    settings = get_settings()
    assert settings.database_url.get_secret_value() == URL
    assert settings.log_level == "DEBUG"
    assert settings.environment is Environment.PRODUCTION
    assert settings.enable_api_docs is False
    assert [str(n) for n in settings.trusted_proxies] == ["172.16.0.0/12"]


def test_database_url_is_required(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DIGARTA_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError, match="database_url"):
        get_settings()


def test_rejects_other_database_schemes() -> None:
    with pytest.raises(ValidationError, match="postgresql\\+psycopg"):
        Settings(database_url="sqlite:///x.db")


def test_rejects_invalid_values() -> None:
    with pytest.raises(ValidationError):
        Settings(database_url=URL, log_level="LOUD")
    with pytest.raises(ValidationError):
        Settings(database_url=URL, readiness_timeout_seconds=0)


def test_secret_is_masked_in_repr_and_errors() -> None:
    settings = Settings(database_url=URL)
    assert "s3cret" not in repr(settings)
    assert "s3cret" not in str(settings.model_dump())
    with pytest.raises(ValidationError) as excinfo:
        Settings(database_url="mysql://user:s3cret@db/x")
    assert "s3cret" not in str(excinfo.value)


def test_insecure_cookies_rejected_in_production() -> None:
    with pytest.raises(ValidationError, match="cookie_secure"):
        Settings(database_url=URL, cookie_secure=False)
    settings = Settings(database_url=URL, cookie_secure=False, environment=Environment.DEVELOPMENT)
    assert settings.cookie_secure is False
    assert settings.session_idle_minutes == 120
    assert settings.session_max_hours == 24


def test_outbound_allowlist_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIGARTA_DATABASE_URL", URL)
    monkeypatch.setenv("DIGARTA_OUTBOUND_ALLOWED_PRIVATE", " Paperless, 192.168.1.0/24 ,, ")
    settings = get_settings()
    assert settings.outbound_allowed_private == ("paperless", "192.168.1.0/24")
    assert settings.outbound_allowlist.hosts == {"paperless"}
    monkeypatch.delenv("DIGARTA_OUTBOUND_ALLOWED_PRIVATE")
    assert Settings(database_url=URL).outbound_allowed_private == ()


@pytest.mark.parametrize("value", ["bad host!", 5])
def test_outbound_allowlist_rejects_bad_values(value: object) -> None:
    with pytest.raises(ValidationError, match="outbound_allowed_private"):
        Settings(database_url=URL, outbound_allowed_private=value)
