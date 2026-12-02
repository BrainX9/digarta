"""Which outbound targets DIGARTA may connect to (SSRF protection, ADR-0011).

- Public addresses are allowed over HTTPS only.
- Private and other non-global addresses need an entry in ``DIGARTA_OUTBOUND_ALLOWED_PRIVATE``:
  an IP address or CIDR network allows matching addresses; a host name allows the
  addresses exactly that name resolves to (for example a Docker service name).
- Loopback, link-local (including cloud metadata), unspecified, multicast and reserved
  addresses are always blocked.

Checks run after DNS resolution on every resolved address; the caller connects to a checked
address (see ``digarta.outbound.client``), so a second, different DNS answer cannot be used.
"""

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from urllib.parse import SplitResult, urlsplit

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
type IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
type Resolver = Callable[[str, int], Awaitable[Sequence[str]]]

MAX_URL_LENGTH: Final = 512
_LABEL: Final = r"[a-z0-9](?:[a-z0-9_-]{0,61}[a-z0-9])?"
# Lower-case DNS names; underscores occur in Docker service names.
_HOSTNAME: Final = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*$")
_NAT64: Final = ipaddress.IPv6Network("64:ff9b::/96")
_THIS_NETWORK: Final = ipaddress.IPv4Network("0.0.0.0/8")


class OutboundErrorCode(StrEnum):
    INVALID_URL = "invalid_url"
    TARGET_BLOCKED = "target_blocked"
    HTTPS_REQUIRED = "https_required"
    UNRESOLVABLE = "unresolvable"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    TLS_ERROR = "tls_error"
    INVALID_RESPONSE = "invalid_response"
    CONNECTION_LOST = "connection_lost"  # broken after connecting; the request may have arrived


# Errors that prove the request never reached the target (nothing was sent).
NOT_SENT: Final = frozenset(
    {
        OutboundErrorCode.INVALID_URL,
        OutboundErrorCode.TARGET_BLOCKED,
        OutboundErrorCode.HTTPS_REQUIRED,
        OutboundErrorCode.UNRESOLVABLE,
        OutboundErrorCode.UNREACHABLE,
        OutboundErrorCode.TLS_ERROR,
    }
)


class OutboundError(Exception):
    def __init__(self, code: OutboundErrorCode) -> None:
        super().__init__(code.value)
        self.code = code


@dataclass(frozen=True)
class Allowlist:
    networks: tuple[IPNetwork, ...] = ()
    hosts: frozenset[str] = frozenset()

    @classmethod
    def parse(cls, entries: Iterable[str]) -> Allowlist:
        """Parse host names, IP addresses and CIDR networks; raise ``ValueError`` on bad input."""
        networks: list[IPNetwork] = []
        hosts: set[str] = set()
        for raw in entries:
            entry = raw.strip().lower()
            if not entry:
                continue
            try:
                networks.append(ipaddress.ip_network(entry, strict=False))
                continue
            except ValueError:
                pass
            if not _HOSTNAME.fullmatch(entry) or entry.replace(".", "").isdigit():
                msg = f"not a host name, IP address or CIDR network: {raw.strip()!r}"
                raise ValueError(msg)
            hosts.add(entry)
        return cls(tuple(networks), frozenset(hosts))


@dataclass(frozen=True)
class Target:
    """A checked target: connect to ``address``, but speak to ``host`` (Host header, SNI)."""

    scheme: str
    host: str
    port: int
    address: str


def normalise(address: IPAddress) -> IPAddress:
    """The IPv4 address embedded in IPv4-mapped or NAT64 IPv6 addresses, else the address."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address in _NAT64:
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def always_blocked(address: IPAddress) -> bool:
    address = normalise(address)
    return (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
        or address.is_reserved
        or (isinstance(address, ipaddress.IPv4Address) and address in _THIS_NETWORK)
    )


def is_public(address: IPAddress) -> bool:
    return normalise(address).is_global


def _allowed_private(address: IPAddress, host: str, allowlist: Allowlist) -> bool:
    if host in allowlist.hosts:
        return True
    candidates = {address, normalise(address)}
    return any(
        candidate.version == network.version and candidate in network
        for candidate in candidates
        for network in allowlist.networks
    )


def parse_url(url: str) -> SplitResult:
    """Accept absolute http(s) URLs without credentials, query or fragment."""
    if len(url) > MAX_URL_LENGTH or any(ord(char) < 0x21 or ord(char) == 0x7F for char in url):
        raise OutboundError(OutboundErrorCode.INVALID_URL)
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise OutboundError(OutboundErrorCode.INVALID_URL) from None
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or port == 0
    ):
        raise OutboundError(OutboundErrorCode.INVALID_URL)
    host = parts.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not _HOSTNAME.fullmatch(host):
            raise OutboundError(OutboundErrorCode.INVALID_URL) from None
    return parts


async def system_resolver(host: str, port: int) -> Sequence[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP
        )
    except socket.gaierror, UnicodeError:
        raise OutboundError(OutboundErrorCode.UNRESOLVABLE) from None
    return [str(info[4][0]) for info in infos]


async def check_target(
    url: str, allowlist: Allowlist, resolver: Resolver = system_resolver
) -> Target:
    """Resolve and check ``url``; raise ``OutboundError`` if it must not be contacted."""
    parts = parse_url(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    try:
        literal: IPAddress | None = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    resolved = [str(literal)] if literal is not None else list(await resolver(host, port))
    addresses: list[IPAddress] = []
    for value in resolved:
        try:
            addresses.append(ipaddress.ip_address(value.split("%", 1)[0]))
        except ValueError:
            raise OutboundError(OutboundErrorCode.UNRESOLVABLE) from None
    if not addresses:
        raise OutboundError(OutboundErrorCode.UNRESOLVABLE)
    https_required = False
    for address in addresses:
        if always_blocked(address):
            raise OutboundError(OutboundErrorCode.TARGET_BLOCKED)
        if is_public(address):
            https_required = https_required or parts.scheme != "https"
        elif not _allowed_private(address, host, allowlist):
            raise OutboundError(OutboundErrorCode.TARGET_BLOCKED)
    if https_required:
        raise OutboundError(OutboundErrorCode.HTTPS_REQUIRED)
    return Target(scheme=parts.scheme, host=host, port=port, address=str(addresses[0]))
