"""Client IP address, honouring X-Forwarded-For only from trusted reverse proxies."""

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
