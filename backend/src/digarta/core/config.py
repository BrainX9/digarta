"""Application settings, read from environment variables with the prefix ``DIGARTA_``."""

from enum import StrEnum
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from digarta.outbound.policy import Allowlist


class Environment(StrEnum):
    DEVELOPMENT = "development"
    PRODUCTION = "production"


LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(BaseSettings):
    """Validated runtime configuration. Secrets are ``SecretStr`` and never logged."""

    model_config = SettingsConfigDict(
        env_prefix="DIGARTA_", extra="ignore", frozen=True, hide_input_in_errors=True
    )

    environment: Environment = Environment.PRODUCTION
    database_url: SecretStr = Field(
        description="SQLAlchemy URL, e.g. postgresql+psycopg://user:password@db/digarta",
    )
    log_level: LogLevel = "INFO"
    trusted_proxies: list[IPv4Network | IPv6Network] = Field(default_factory=list)
    enable_api_docs: bool = False
    readiness_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    # Web frontend
    # Built frontend (index.html + assets/); relative to the working directory (/app in the image).
    # Serving is disabled when the directory has no index.html (backend-only development).
    static_dir: Path = Path("static")
    # AGPL-3.0 §13: link to the source of the running version; change it for modified deployments.
    source_url: str = Field(
        default="https://github.com/BrainX9/digarta", pattern=r"^https?://", max_length=512
    )

    # Sessions and login protection (ADR-0004)
    session_idle_minutes: int = Field(default=120, ge=5, le=24 * 60)
    session_max_hours: int = Field(default=24, ge=1, le=24 * 30)
    cookie_secure: bool = True
    login_max_failures_per_user: int = Field(default=5, ge=1, le=100)
    login_max_failures_per_ip: int = Field(default=20, ge=1, le=1000)
    login_window_minutes: int = Field(default=15, ge=1, le=24 * 60)
    login_lockout_minutes: int = Field(default=15, ge=1, le=24 * 60)
    # Personal API keys (FR-05)
    api_keys_max_per_user: int = Field(default=25, ge=1, le=1000)

    # File storage (#16): originals, derived files and in-flight writes below one directory.
    data_dir: Path = Path("/data")
    # Writes are refused below this much free space, so the NAS volume never fills up completely.
    storage_min_free_mb: int = Field(default=1024, ge=0, le=1024 * 1024)

    # Text extraction and OCR (#21, ADR-0006): limits of the sandbox subprocess.
    ocr_concurrency: int = Field(default=1, ge=1, le=4)
    ocr_languages: str = Field(default="deu+eng", pattern=r"^[a-z_]{3,16}(\+[a-z_]{3,16}){0,4}$")
    ocr_timeout_seconds: int = Field(default=600, ge=10, le=3600)
    ocr_memory_mb: int = Field(default=768, ge=128, le=8192)
    ocr_max_processes: int = Field(default=256, ge=8, le=65536)
    ocr_max_pages: int = Field(default=500, ge=1, le=10_000)
    # TrueType font for the generated mail body PDF (#22); Unicode needs it (DejaVu in the image).
    body_font: Path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")

    # Uploads (#14)
    upload_max_mb: int = Field(default=100, ge=1, le=2048)
    upload_rate_limit: int = Field(default=60, ge=1, le=10_000)
    # FR-54: content of COMPLETED and DISCARDED documents is deleted after this many days.
    retention_days: int = Field(default=30, ge=0, le=365)
    upload_rate_window_minutes: int = Field(default=10, ge=1, le=24 * 60)

    # External credentials (ADR-0005): Base64 master key file, e.g. a Docker secret. Without
    # it DIGARTA runs, but Paperless-ngx tokens cannot be stored or used.
    secret_key_file: Path | None = None
    # Outbound connections (ADR-0011). Private targets need an entry here: comma-separated
    # host names, IP addresses or CIDR networks, e.g. "paperless,192.168.1.0/24".
    outbound_allowed_private: Annotated[tuple[str, ...], NoDecode] = ()
    outbound_timeout_seconds: float = Field(default=15.0, ge=1, le=120)
    # Paperless-ngx token checks per user, so tokens cannot be guessed through DIGARTA (#26).
    paperless_check_rate_limit: int = Field(default=10, ge=1, le=1000)
    paperless_check_rate_window_minutes: int = Field(default=10, ge=1, le=24 * 60)
    # Metadata caches older than this are refreshed by the worker (#27); 6 hours by default.
    paperless_metadata_max_age_minutes: int = Field(default=360, ge=15, le=7 * 24 * 60)
    # Update hint for admins (0.3.0): at most once a day the latest stable release is read from
    # the GitHub API (no user or instance data is sent). "false" switches it off.
    update_check: bool = True

    # Server (``digarta serve``)
    # Binding all interfaces is container-internal; Compose decides what is published.
    listen_host: str = "0.0.0.0"  # noqa: S104  # nosec B104
    listen_port: int = Field(default=8000, ge=1, le=65535)
    auto_migrate: bool = True

    # Background worker (ADR-0002)
    worker_concurrency: int = Field(default=2, ge=1, le=16)
    job_retention_days: int = Field(default=7, ge=1, le=365)

    @field_validator("database_url")
    @classmethod
    def _require_postgres_psycopg(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("postgresql+psycopg://"):
            msg = "must use the postgresql+psycopg:// scheme"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _secure_cookies_in_production(self) -> Settings:
        if self.environment is Environment.PRODUCTION and not self.cookie_secure:
            msg = "cookie_secure must be true in production"
            raise ValueError(msg)
        return self

    @field_validator("outbound_allowed_private", mode="before")
    @classmethod
    def _split_allowlist(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.split(",")
        if isinstance(value, list | tuple):
            entries = tuple(str(entry).strip().lower() for entry in value if str(entry).strip())
            Allowlist.parse(entries)  # raises ValueError for malformed entries
            return entries
        return value

    @property
    def outbound_allowlist(self) -> Allowlist:
        return Allowlist.parse(self.outbound_allowed_private)

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (read once from the environment)."""
    return Settings()  # values come from the environment
