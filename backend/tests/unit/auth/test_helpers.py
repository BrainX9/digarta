import uuid
from ipaddress import ip_network

import pytest
from starlette.requests import Request

from digarta.auth.client_ip import client_ip
from digarta.auth.permissions import ObjectNotFoundError, ensure_owner
from digarta.auth.principal import Principal
from digarta.auth.tokens import matches, new_token, token_hash
from digarta.users.models import Role

TRUSTED = [ip_network("172.16.0.0/12")]


def _request(peer: str | None, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded else []
    scope = {"type": "http", "headers": headers, "client": (peer, 1234) if peer else None}
    return Request(scope)


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        ("198.51.100.7", "203.0.113.9", "198.51.100.7"),  # untrusted peer: header ignored
        ("172.18.0.2", "203.0.113.9", "203.0.113.9"),  # trusted proxy
        ("172.18.0.2", "203.0.113.9, 172.18.0.5", "203.0.113.9"),  # chain of proxies
        ("172.18.0.2", "6.6.6.6, 203.0.113.9", "203.0.113.9"),  # spoofed left part ignored
        ("172.18.0.2", None, "172.18.0.2"),
        ("172.18.0.2", "172.18.0.9", "172.18.0.9"),  # only proxies: leftmost
        ("172.18.0.2", "not-an-ip", "172.18.0.2"),
        ("testclient", "203.0.113.9", "testclient"),  # non-IP peer is never trusted
        (None, None, None),
    ],
)
def test_client_ip(peer: str | None, forwarded: str | None, expected: str | None) -> None:
    assert client_ip(_request(peer, forwarded), TRUSTED) == expected


def test_client_ip_without_trusted_proxies() -> None:
    assert client_ip(_request("172.18.0.2", "203.0.113.9"), []) == "172.18.0.2"


def test_tokens_are_random_and_hashed() -> None:
    first, second = new_token(), new_token()
    assert first != second
    assert len(first) >= 43
    assert matches(first, token_hash(first))
    assert not matches(second, token_hash(first))


def _principal(role: Role) -> Principal:
    return Principal(user_id=uuid.uuid4(), username="x", role=role, auth_method="session")


def test_owner_is_allowed() -> None:
    principal = _principal(Role.USER)
    ensure_owner(principal, principal.user_id)


@pytest.mark.parametrize("role", [Role.USER, Role.ADMIN])
def test_nobody_else_is_allowed_not_even_admins(role: Role) -> None:
    principal = _principal(role)
    assert principal.is_admin is (role is Role.ADMIN)
    with pytest.raises(ObjectNotFoundError):
        ensure_owner(principal, uuid.uuid4())
