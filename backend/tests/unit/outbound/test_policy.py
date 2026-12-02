"""SSRF policy (ADR-0011, #26): which targets may be contacted."""

import asyncio
import ipaddress
from collections.abc import Sequence

import pytest
from hypothesis import given
from hypothesis import strategies as st

from digarta.outbound.policy import (
    Allowlist,
    OutboundError,
    OutboundErrorCode,
    always_blocked,
    check_target,
    is_public,
    normalise,
    parse_url,
    system_resolver,
)

NONE = Allowlist()


def resolver(*answers: str):  # type: ignore[no-untyped-def]
    async def resolve(host: str, port: int) -> Sequence[str]:
        return list(answers)

    return resolve


async def _code(url: str, allowlist: Allowlist = NONE, *answers: str) -> str:
    try:
        await check_target(url, allowlist, resolver(*answers))
    except OutboundError as exc:
        return exc.code.value
    return "ok"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.org/",
        "https://user:pw@example.org/",
        "https://user@example.org/",
        "https://example.org/?q=1",
        "https://example.org/#x",
        "https:///path",
        "https://exa mple.org/",
        "https://example.org:0/",
        "https://example.org:99999/",
        "https://bad_host-.org/",
        "https://example.org/\x00",
        "https://" + "a" * 600 + ".org/",
        "//example.org/",
        "https://[::1/",
    ],
)
def test_invalid_urls(url: str) -> None:
    with pytest.raises(OutboundError) as caught:
        parse_url(url)
    assert caught.value.code is OutboundErrorCode.INVALID_URL


@pytest.mark.parametrize(
    "url", ["https://Paperless.Example.org:8443/base", "http://paperless:8000", "http://10.0.0.5"]
)
def test_valid_urls(url: str) -> None:
    assert parse_url(url).hostname


@pytest.mark.parametrize(
    ("url", "answers", "allowlist", "expected"),
    [
        # Public targets: HTTPS only.
        ("https://paperless.example.org/", ["93.184.215.14"], NONE, "ok"),
        ("http://paperless.example.org/", ["93.184.215.14"], NONE, "https_required"),
        ("https://[2a00:1450:4001::1]/", [], NONE, "ok"),
        # Private targets need an entry.
        ("http://paperless:8000/", ["172.18.0.5"], NONE, "target_blocked"),
        ("http://paperless:8000/", ["172.18.0.5"], Allowlist.parse(["paperless"]), "ok"),
        ("http://other:8000/", ["172.18.0.5"], Allowlist.parse(["paperless"]), "target_blocked"),
        ("http://192.168.1.10/", [], Allowlist.parse(["192.168.1.0/24"]), "ok"),
        ("http://192.168.2.10/", [], Allowlist.parse(["192.168.1.0/24"]), "target_blocked"),
        ("http://nas.lan/", ["192.168.1.10"], Allowlist.parse(["192.168.1.10"]), "ok"),
        ("https://[fd00::5]/", [], Allowlist.parse(["fd00::/8"]), "ok"),
        ("https://[fd00::5]/", [], NONE, "target_blocked"),
        ("http://100.64.1.1/", [], NONE, "target_blocked"),  # carrier-grade NAT
        ("http://[::ffff:192.168.1.10]/", [], Allowlist.parse(["192.168.1.0/24"]), "ok"),
        # Always blocked, even when listed.
        ("http://localhost/", ["127.0.0.1"], Allowlist.parse(["localhost"]), "target_blocked"),
        ("http://127.0.0.1/", [], Allowlist.parse(["127.0.0.0/8"]), "target_blocked"),
        ("http://[::1]/", [], Allowlist.parse(["::1"]), "target_blocked"),
        ("http://169.254.169.254/", [], Allowlist.parse(["169.254.0.0/16"]), "target_blocked"),
        ("http://[fe80::1]/", [], Allowlist.parse(["fe80::/10"]), "target_blocked"),
        ("http://0.0.0.0/", [], Allowlist.parse(["0.0.0.0/8"]), "target_blocked"),
        ("http://0.1.2.3/", [], Allowlist.parse(["0.0.0.0/8"]), "target_blocked"),
        ("http://224.0.0.1/", [], NONE, "target_blocked"),
        ("http://240.0.0.1/", [], NONE, "target_blocked"),
        ("http://[::ffff:127.0.0.1]/", [], NONE, "target_blocked"),
        ("http://[64:ff9b::a9fe:a9fe]/", [], NONE, "target_blocked"),  # NAT64 metadata
        # Every resolved address counts (DNS rebinding with mixed answers).
        ("https://mixed.example/", ["93.184.215.14", "10.0.0.1"], NONE, "target_blocked"),
        ("https://mixed.example/", ["93.184.215.14", "127.0.0.1"], NONE, "target_blocked"),
        ("https://empty.example/", [], NONE, "unresolvable"),
        ("https://garbage.example/", ["not-an-ip"], NONE, "unresolvable"),
        ("http://nas.lan/", ["fe80::1%eth0"], Allowlist.parse(["nas.lan"]), "target_blocked"),
    ],
)
async def test_targets(url: str, answers: list[str], allowlist: Allowlist, expected: str) -> None:
    assert await _code(url, allowlist, *answers) == expected


async def test_target_connects_to_the_first_checked_address() -> None:
    target = await check_target(
        "http://paperless:8000/x", Allowlist.parse(["paperless"]), resolver("172.18.0.5")
    )
    assert (target.scheme, target.host, target.port, target.address) == (
        "http",
        "paperless",
        8000,
        "172.18.0.5",
    )
    default = await check_target("https://p.example/", NONE, resolver("93.184.215.14"))
    assert default.port == 443


@pytest.mark.parametrize(
    "entry", ["bad host", "-x", "10.0.0", "300.1.1.1", "a/b", "http://paperless"]
)
def test_allowlist_rejects_bad_entries(entry: str) -> None:
    with pytest.raises(ValueError, match="not a host name"):
        Allowlist.parse([entry])


def test_allowlist_parses_and_ignores_blanks() -> None:
    allowlist = Allowlist.parse([" Paperless ", "", "10.0.0.0/8", "192.168.1.5", "fd00::/8"])
    assert allowlist.hosts == {"paperless"}
    assert [str(n) for n in allowlist.networks] == ["10.0.0.0/8", "192.168.1.5/32", "fd00::/8"]


@given(st.ip_addresses())
def test_blocked_addresses_are_blocked_even_when_listed(address: object) -> None:
    ip = ipaddress.ip_address(address)  # type: ignore[arg-type]
    everything = Allowlist.parse(["0.0.0.0/0", "::/0"])
    code = asyncio.run(_code("https://name.example/", everything, str(ip)))
    if always_blocked(ip):
        assert code == "target_blocked"
    else:
        assert code == "ok"
    if is_public(ip) and not always_blocked(ip):
        assert asyncio.run(_code("http://name.example/", NONE, str(ip))) == "https_required"
        assert not normalise(ip).is_private


@given(st.ip_addresses(v=4))
def test_mapped_addresses_behave_like_ipv4(address: ipaddress.IPv4Address) -> None:
    mapped = ipaddress.IPv6Address(f"::ffff:{address}")
    assert always_blocked(mapped) == always_blocked(address)
    assert is_public(mapped) == is_public(address)


async def test_system_resolver() -> None:
    assert "127.0.0.1" in await system_resolver("localhost", 80)
    with pytest.raises(OutboundError) as caught:
        await system_resolver("does-not-exist.invalid", 80)
    assert caught.value.code is OutboundErrorCode.UNRESOLVABLE
