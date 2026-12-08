"""Public base URL for links in API answers (0.8.0): forwarded headers count only from a
trusted reverse proxy; hosts that are not plain names or addresses give no link."""

from ipaddress import ip_network

import pytest
from starlette.requests import Request

from digarta.auth.client_ip import public_base_url

TRUSTED = [ip_network("10.0.0.0/8")]


def _request(peer: str, host: str, scheme: str = "http", **headers: str) -> Request:
    raw = [(b"host", host.encode())] + [
        (key.replace("_", "-").encode(), value.encode()) for key, value in headers.items()
    ]
    return Request(
        {
            "type": "http",
            "scheme": scheme,
            "server": ("digarta", 8000),
            "client": (peer, 50000),
            "path": "/",
            "headers": raw,
        }
    )


def test_direct_requests_use_their_own_address() -> None:
    request = _request("192.0.2.7", "nas.example:8030", x_forwarded_proto="https")
    assert public_base_url(request, TRUSTED) == "http://nas.example:8030"


def test_trusted_proxies_set_scheme_and_host() -> None:
    request = _request(
        "10.1.2.3",
        "digarta:8000",
        x_forwarded_proto="https",
        x_forwarded_host="digarta.example.org, other",
    )
    assert public_base_url(request, TRUSTED) == "https://digarta.example.org"


@pytest.mark.parametrize("host", ["evil.example/path", "a b", "", "x" * 300, "host:99999999"])
def test_odd_hosts_give_no_link(host: str) -> None:
    assert public_base_url(_request("192.0.2.7", host), TRUSTED) is None


def test_ipv6_hosts() -> None:
    assert public_base_url(_request("192.0.2.7", "[2001:db8::1]:8030"), []) == (
        "http://[2001:db8::1]:8030"
    )
