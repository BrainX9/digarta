"""API key format, prefix parsing and scope enforcement without a database."""

import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from digarta.auth import api_keys, dependencies
from digarta.auth.principal import Principal, Scope
from digarta.core.config import Settings
from digarta.users.models import Role


def test_prefix_alphabet_and_length() -> None:
    for _ in range(50):
        prefix = api_keys._new_prefix()
        assert len(prefix) == api_keys.PREFIX_LENGTH
        assert set(prefix) <= set("abcdefghijklmnopqrstuvwxyz234567")


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("dgk_abcdefgh2345_" + "A" * 43, "abcdefgh2345"),
        ("dgk_abcdefgh2345_" + "-_" * 21 + "z", "abcdefgh2345"),
        ("dgk_abcdefgh2345_" + "A" * 42, None),
        ("dgk_abcdefgh2345_" + "A" * 44, None),
        ("dgk_ABCDEFGH2345_" + "A" * 43, None),
        ("dgk_abcdefgh0145_" + "A" * 43, None),
        ("xyz_abcdefgh2345_" + "A" * 43, None),
        ("dgk_abcdefgh2345_" + "A" * 42 + "!", None),
        ("dgk_abcdefgh2345_" + "A" * 43 + "\n", None),
        ("", None),
    ],
)
def test_parse_prefix(key: str, expected: str | None) -> None:
    assert api_keys.parse_prefix(key) == expected


async def test_missing_scope_is_forbidden(
    monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    scopeless = Principal(
        user_id=uuid.uuid4(),
        username="probe",
        role=Role.USER,
        auth_method="api_key",
        scopes=frozenset(),
    )
    authenticator = MagicMock(authenticate=AsyncMock(return_value=scopeless))
    monkeypatch.setattr(dependencies, "API_KEY_AUTHENTICATOR", authenticator)
    dependency = dependencies.require_scope(Scope.UPLOAD)
    with pytest.raises(HTTPException) as raised:
        await dependency(MagicMock(), AsyncMock(), settings, MagicMock())
    assert raised.value.status_code == 403
