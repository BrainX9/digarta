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
from typing import BinaryIO, Final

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
class _Body:
    params: Mapping[str, str | int]
    data: Mapping[str, str | list[str]] | None
    files: Mapping[str, tuple[str, BinaryIO, str]] | None
    json_body: object
    max_bytes: int
    deadline: float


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
        data: Mapping[str, str | list[str]] | None = None,
        files: Mapping[str, tuple[str, BinaryIO, str]] | None = None,
        json_body: object = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
        timeout_seconds: float | None = None,
    ) -> OutboundResponse:
        """``url`` has no query string; query parameters go into ``params``.

        ``data`` and ``files`` send a multipart form (uploads), ``json_body`` a JSON document.
        ``timeout_seconds`` replaces
        the client's overall deadline for this request.
        """
        deadline = timeout_seconds or self.timeout_seconds
        body = _Body(params or {}, data, files, json_body, max_bytes, deadline)
        try:
            async with asyncio.timeout(deadline):
                return await self._request(method, url, headers or {}, body)
        except TimeoutError:
            raise OutboundError(OutboundErrorCode.TIMEOUT) from None

    async def _request(
        self, method: str, url: str, headers: Mapping[str, str], body: _Body
    ) -> OutboundResponse:
        max_bytes = body.max_bytes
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
        timeout = httpx2.Timeout(body.deadline, connect=min(CONNECT_TIMEOUT_SECONDS, body.deadline))
        async with httpx2.AsyncClient(
            transport=self.transport, trust_env=False, follow_redirects=False, timeout=timeout
        ) as client:
            try:
                request = client.build_request(
                    method,
                    pinned,
                    headers=request_headers,
                    params=dict(body.params),
                    data=dict(body.data) if body.data is not None else None,
                    files=dict(body.files) if body.files is not None else None,
                    json=body.json_body,
                    extensions=extensions,
                )
                response = await client.send(request, stream=True)
                try:
                    if response.is_redirect:
                        raise OutboundError(OutboundErrorCode.INVALID_RESPONSE)
                    received = bytearray()
                    async for chunk in response.aiter_bytes():
                        received.extend(chunk)
                        if len(received) > max_bytes:
                            raise OutboundError(OutboundErrorCode.INVALID_RESPONSE)
                    return OutboundResponse(response.status_code, response.headers, bytes(received))
                finally:
                    await response.aclose()
            except httpx2.ConnectTimeout:  # nothing was sent
                raise OutboundError(OutboundErrorCode.UNREACHABLE) from None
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
            except httpx2.TransportError:  # broken after connecting: the request may have arrived
                raise OutboundError(OutboundErrorCode.CONNECTION_LOST) from None
