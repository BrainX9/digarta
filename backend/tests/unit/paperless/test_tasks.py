"""Production helpers of the metadata jobs (#27)."""

from pathlib import Path

from digarta.core.config import Settings
from digarta.core.crypto import generate_key
from digarta.paperless import tasks

URL = "postgresql+psycopg://user:pw@db/digarta"


def test_secret_box(tmp_path: Path) -> None:
    assert tasks.secret_box(Settings(database_url=URL)) is None
    broken = tmp_path / "broken.key"
    broken.write_text("nope")
    assert tasks.secret_box(Settings(database_url=URL, secret_key_file=broken)) is None
    good = tmp_path / "good.key"
    good.write_text(generate_key())
    assert tasks.secret_box(Settings(database_url=URL, secret_key_file=good)) is not None


def test_outbound_client_uses_the_settings() -> None:
    settings = Settings(
        database_url=URL, outbound_allowed_private=("paperless",), outbound_timeout_seconds=7
    )
    client = tasks.outbound_client(settings)
    assert client.allowlist.hosts == {"paperless"}
    assert client.timeout_seconds == 7
