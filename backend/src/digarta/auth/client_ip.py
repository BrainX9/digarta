"""Client IP address and public base URL, honouring forwarded headers only from trusted proxies."""

import re
from ipaddress import IPv4Network, IPv6Network, ip_address

from fastapi import Request

type Network = IPv4Network | IPv6Network


def _trusted(address: str, trusted: list[Network]) -> bool:
    try:
        parsed = ip_address(address)
    except ValueError:
        return False
    return any(parsed in network for network in trusted)


def client_ip(request: Request, trusted: list[Network]) -> str | None:
    peer = request.client.host if request.client else None
    if peer is None or not _trusted(peer, trusted):
        return peer
    forwarded = request.headers.get("x-forwarded-for", "")
    hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
    # Walk from the nearest hop; the first address not belonging to a trusted proxy is the client.
    for hop in reversed(hops):
        if not _trusted(hop, trusted):
            try:
                return str(ip_address(hop))
            except ValueError:
                return peer
    return hops[0] if hops else peer


_HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?$|^\[[0-9A-Fa-f:.]{2,45}\](:[0-9]{1,5})?$")


def public_base_url(request: Request, trusted: list[Network]) -> str | None:
    """``scheme://host`` the client used (0.8.0, links in API answers). Behind a trusted
    reverse proxy its X-Forwarded-Proto and X-Forwarded-Host count; otherwise the request
    itself. None if the host is not a plain host name or address (the link is then left out)."""
    scheme, host = request.url.scheme, request.headers.get("host", "")
    peer = request.client.host if request.client else None
    if peer is not None and _trusted(peer, trusted):
        forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        forwarded_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        scheme = forwarded_proto.lower() or scheme
        host = forwarded_host or host
    if scheme not in ("http", "https") or not _HOST.fullmatch(host):
        return None
    return f"{scheme}://{host}"
