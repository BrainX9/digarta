"""HTTP requests to checked outbound targets (ADR-0011).

Every request:

- checks the target with ``check_target`` and connects to exactly the checked address,
  while the Host header and TLS SNI keep the original name (certificates are verified
  against that name);
- follows no redirects and ignores proxy settings from the environment;
- has a connect timeout and an overall deadline;
- reads at most ``max_bytes`` of the response body.

Error details from the remote side are never passed on; callers only see an error code.
"""

import asyncio
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

import httpx2

from digarta.outbound.policy import (
    Allowlist,
    OutboundError,
    OutboundErrorCode,
    Resolver,
    check_target,
    system_resolver,
)

CONNECT_TIMEOUT_SECONDS: Final = 5.0
DEFAULT_MAX_BYTES: Final = 1024 * 1024


@dataclass(frozen=True)
class OutboundResponse:
    status_code: int
    headers: httpx2.Headers
    body: bytes


def _is_tls_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


@dataclass(frozen=True)
class OutboundClient:
    allowlist: Allowlist
    timeout_seconds: float
    resolver: Resolver = system_resolver
    # Tests replace the network layer; production uses httpx2's default transport.
    transport: httpx2.AsyncBaseTransport | None = None

    async def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str | int] | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> OutboundResponse:
        """``url`` has no query string; query parameters go into ``params``."""
        try:
            async with asyncio.timeout(self.timeout_seconds):
                return await self._request(method, url, headers or {}, params or {}, max_bytes)
        except TimeoutError:
            raise OutboundError(OutboundErrorCode.TIMEOUT) from None

    async def _request(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str],
        params: Mapping[str, str | int],
        max_bytes: int,
    ) -> OutboundResponse:
        target = await check_target(url, self.allowlist, self.resolver)
        original = httpx2.URL(url)
        pinned = original.copy_with(host=target.address)
        # No compression: the size limit then applies to what is actually transferred.
        request_headers = {
            **headers,
            "Host": original.netloc.decode("ascii"),
            "Accept-Encoding": "identity",
        }
        extensions = {"sni_hostname": target.host} if target.scheme == "https" else {}
        timeout = httpx2.Timeout(
            self.timeout_seconds, connect=min(CONNECT_TIMEOUT_SECONDS, self.timeout_seconds)
        )
        async with httpx2.AsyncClient(
            transport=self.transport, trust_env=False, follow_redirects=False, timeout=timeout
        ) as client:
            try:
                request = client.build_request(
                    method,
                    pinned,
                    headers=request_headers,
                    params=dict(params),
                    extensions=extensions,
                )
                response = await client.send(request, stream=True)
                try:
                    if response.is_redirect:
                        raise OutboundError(OutboundErrorCode.INVALID_RESPONSE)
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > max_bytes:
                            raise OutboundError(OutboundErrorCode.INVALID_RESPONSE)
                    return OutboundResponse(response.status_code, response.headers, bytes(body))
                finally:
                    await response.aclose()
            except httpx2.TimeoutException:
                raise OutboundError(OutboundErrorCode.TIMEOUT) from None
            except httpx2.ConnectError as exc:
                code = (
                    OutboundErrorCode.TLS_ERROR
                    if _is_tls_error(exc)
                    else OutboundErrorCode.UNREACHABLE
                )
                raise OutboundError(code) from None
            except httpx2.ProtocolError, httpx2.DecodingError:
                raise OutboundError(OutboundErrorCode.INVALID_RESPONSE) from None
            except httpx2.TransportError:
                raise OutboundError(OutboundErrorCode.UNREACHABLE) from None
