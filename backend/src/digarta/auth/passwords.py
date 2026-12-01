"""Argon2id password hashing and password policy (NIST SP 800-63B style)."""

import secrets
from functools import cache
from typing import Final

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_PASSWORD_LENGTH: Final = 12
# Upper bound keeps hashing cost predictable (no denial of service with huge inputs).
MAX_PASSWORD_LENGTH: Final = 256

# argon2-cffi defaults follow the RFC 9106 low-memory profile: Argon2id, t=3, m=64 MiB, p=4.
_hasher = PasswordHasher()


class PasswordPolicyError(ValueError):
    """The password does not satisfy the policy."""


def check_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        msg = f"password must have at least {MIN_PASSWORD_LENGTH} characters"
        raise PasswordPolicyError(msg)
    if len(password) > MAX_PASSWORD_LENGTH:
        msg = f"password must have at most {MAX_PASSWORD_LENGTH} characters"
        raise PasswordPolicyError(msg)
    if not password.strip():
        msg = "password must not consist of whitespace only"
        raise PasswordPolicyError(msg)


def hash_password(password: str) -> str:
    """Hash a new password after checking the policy."""
    check_policy(password)
    return _hasher.hash(password)


def rehash(password: str) -> str:
    """Hash an already accepted password with current parameters (no policy check)."""
    return _hasher.hash(password)


@cache
def _dummy_hash() -> str:
    return _hasher.hash(secrets.token_urlsafe(24))


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Constant-effort verification: unknown users are checked against a dummy hash."""
    if len(password) > MAX_PASSWORD_LENGTH:
        password = password[:MAX_PASSWORD_LENGTH]
        stored_hash = None  # never accept, but spend the same time
    try:
        return _hasher.verify(stored_hash or _dummy_hash(), password) and stored_hash is not None
    except VerifyMismatchError, VerificationError, InvalidHashError:
        return False


def needs_rehash(stored_hash: str) -> bool:
    return _hasher.check_needs_rehash(stored_hash)
