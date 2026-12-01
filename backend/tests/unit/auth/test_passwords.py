import pytest
from argon2 import PasswordHasher, Type

from digarta.auth import passwords
from digarta.auth.passwords import (
    MAX_PASSWORD_LENGTH,
    PasswordPolicyError,
    check_policy,
    hash_password,
    needs_rehash,
    rehash,
    verify_password,
)

GOOD = "correct horse battery"


def test_production_parameters_follow_rfc_9106_low_memory() -> None:
    hasher = PasswordHasher()
    assert (hasher.type, hasher.time_cost, hasher.memory_cost, hasher.parallelism) == (
        Type.ID,
        3,
        65536,
        4,
    )


def test_hash_and_verify() -> None:
    stored = hash_password(GOOD)
    assert stored.startswith("$argon2id$")
    assert verify_password(stored, GOOD)
    assert not verify_password(stored, GOOD + "x")


@pytest.mark.parametrize(
    ("password", "message"),
    [("short", "at least"), ("x" * (MAX_PASSWORD_LENGTH + 1), "at most"), (" " * 12, "whitespace")],
)
def test_policy_rejects(password: str, message: str) -> None:
    with pytest.raises(PasswordPolicyError, match=message):
        check_policy(password)


def test_policy_accepts_long_passphrase_without_character_classes() -> None:
    check_policy("all lowercase words are fine")


def test_unknown_user_and_garbage_hash_never_verify() -> None:
    assert not verify_password(None, GOOD)
    assert not verify_password("not-a-hash", GOOD)


def test_overlong_password_is_never_accepted() -> None:
    long_password = "y" * (MAX_PASSWORD_LENGTH + 10)
    stored = rehash(long_password[:MAX_PASSWORD_LENGTH])
    assert not verify_password(stored, long_password)


def test_needs_rehash_when_parameters_change(monkeypatch: pytest.MonkeyPatch) -> None:
    stored = hash_password(GOOD)
    assert not needs_rehash(stored)
    monkeypatch.setattr(
        passwords, "_hasher", PasswordHasher(time_cost=2, memory_cost=2048, parallelism=1)
    )
    assert needs_rehash(stored)
