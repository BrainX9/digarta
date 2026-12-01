import uuid
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from digarta.auth import service, throttle
from digarta.auth.principal import Principal
from digarta.core.config import Settings
from digarta.core.deps import get_now
from digarta.users.models import Role


def test_get_now_is_timezone_aware() -> None:
    now = get_now()
    assert now.tzinfo is UTC
    assert abs((datetime.now(UTC) - now).total_seconds()) < 5


def test_throttle_keys_without_client_ip(settings: Settings) -> None:
    keys = throttle.keys_for(" Alice ", None, settings)
    assert len(keys) == 1
    assert keys[0] == throttle.user_key("alice", settings)
    assert keys[0].limit == settings.login_max_failures_per_user
    with_ip = throttle.keys_for("alice", "192.0.2.1", settings)
    assert with_ip[1].limit == settings.login_max_failures_per_ip


async def test_logout_without_session_id_only_audits() -> None:
    db = MagicMock()
    db.commit = AsyncMock()
    db.execute = AsyncMock()
    principal = Principal(user_id=uuid.uuid4(), username="k", role=Role.USER, auth_method="api_key")
    await service.logout(db, principal)
    db.execute.assert_not_called()
    db.add.assert_called_once()
    db.commit.assert_awaited_once()
