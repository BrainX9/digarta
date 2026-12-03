"""Outbound client (ADR-0011, #26): pinned address, no redirects, limits, error mapping."""

import ssl
from collections.abc import Callable, Sequence

import httpx2
import pytest

from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist, OutboundError, OutboundErrorCode

Handler = Callable[[httpx2.Request], httpx2.Response]
seen: list[httpx2.Request] = []


async def _resolve(host: str, port: int) -> Sequence[str]:
    return {"paperless": ["172.18.0.5"], "public.example": ["93.184.215.14"]}[host]


def _client(handler: Handler, timeout: float = 5.0) -> OutboundClient:
    def record(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return handler(request)

    return OutboundClient(
        allowlist=Allowlist.parse(["paperless"]),
        timeout_seconds=timeout,
        resolver=_resolve,
        transport=httpx2.MockTransport(record),
    )


@pytest.fixture(autouse=True)
def _reset() -> None:
    seen.clear()


async def test_connects_to_the_checked_address_with_the_original_host() -> None:
    client = _client(lambda r: httpx2.Response(200, content=b"ok"))
    response = await client.request(
        "GET", "http://paperless:8000/api/profile/", headers={"Accept": "x"}
    )
    assert (response.status_code, response.body) == (200, b"ok")
    request = seen[0]
    assert str(request.url) == "http://172.18.0.5:8000/api/profile/"
    assert request.headers["host"] == "paperless:8000"
    assert request.headers["accept"] == "x"
    assert request.headers["accept-encoding"] == "identity"
    assert "sni_hostname" not in request.extensions


async def test_https_keeps_the_name_for_sni() -> None:
    client = _client(lambda r: httpx2.Response(200))
    await client.request("GET", "https://public.example/x")
    assert str(seen[0].url) == "https://93.184.215.14/x"
    assert seen[0].extensions["sni_hostname"] == "public.example"
    assert seen[0].headers["host"] == "public.example"


async def test_blocked_targets_are_never_contacted() -> None:
    client = _client(lambda r: httpx2.Response(200))
    with pytest.raises(OutboundError) as caught:
        await client.request("GET", "http://public.example/")
    assert caught.value.code is OutboundErrorCode.HTTPS_REQUIRED
    assert seen == []


async def test_redirects_are_not_followed() -> None:
    client = _client(
        lambda r: httpx2.Response(302, headers={"Location": "http://169.254.169.254/"})
    )
    with pytest.raises(OutboundError) as caught:
        await client.request("GET", "http://paperless/")
    assert caught.value.code is OutboundErrorCode.INVALID_RESPONSE
    assert len(seen) == 1


async def test_large_responses_are_cut_off() -> None:
    client = _client(lambda r: httpx2.Response(200, content=b"x" * 2048))
    assert len((await client.request("GET", "http://paperless/", max_bytes=2048)).body) == 2048
    with pytest.raises(OutboundError) as caught:
        await client.request("GET", "http://paperless/", max_bytes=2047)
    assert caught.value.code is OutboundErrorCode.INVALID_RESPONSE


async def test_proxy_variables_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    client = _client(lambda r: httpx2.Response(200))
    await client.request("GET", "http://paperless/")
    assert seen[0].url.host == "172.18.0.5"


def _raise(exc: Exception) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise exc

    return handler


def _tls_failure() -> Exception:
    try:
        raise ssl.SSLCertVerificationError("certificate verify failed")
    except ssl.SSLError as cause:
        try:
            raise httpx2.ConnectError("tls") from cause
        except httpx2.ConnectError as exc:
            return exc


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (httpx2.ConnectTimeout("t"), OutboundErrorCode.UNREACHABLE),
        (httpx2.ReadTimeout("t"), OutboundErrorCode.TIMEOUT),
        (httpx2.ConnectError("refused"), OutboundErrorCode.UNREACHABLE),
        (_tls_failure(), OutboundErrorCode.TLS_ERROR),
        (httpx2.RemoteProtocolError("bad"), OutboundErrorCode.INVALID_RESPONSE),
        (httpx2.DecodingError("bad"), OutboundErrorCode.INVALID_RESPONSE),
        (httpx2.ReadError("reset"), OutboundErrorCode.CONNECTION_LOST),
    ],
)
async def test_network_errors_become_codes(exc: Exception, code: OutboundErrorCode) -> None:
    with pytest.raises(OutboundError) as caught:
        await _client(_raise(exc)).request("GET", "http://paperless/")
    assert caught.value.code is code
    assert caught.value.__cause__ is None  # no remote details are passed on


async def test_overall_deadline() -> None:
    async def slow(host: str, port: int) -> Sequence[str]:
        import asyncio

        await asyncio.sleep(5)
        return ["172.18.0.5"]

    client = OutboundClient(
        allowlist=Allowlist.parse(["paperless"]), timeout_seconds=0.05, resolver=slow
    )
    with pytest.raises(OutboundError) as caught:
        await client.request("GET", "http://paperless/")
    assert caught.value.code is OutboundErrorCode.TIMEOUT


async def test_multipart_upload_with_its_own_deadline(tmp_path: object) -> None:
    import io

    client = _client(lambda r: httpx2.Response(200, content=b'"task"'), timeout=1)
    response = await client.request(
        "POST",
        "http://paperless/api/documents/post_document/",
        data={"title": "Rechnung", "tags": ["3", "4"]},
        files={"document": ("a.pdf", io.BytesIO(b"%PDF-1.7 synthetic"), "application/pdf")},
        timeout_seconds=30,
    )
    assert response.body == b'"task"'
    sent = seen[0]
    assert sent.headers["content-type"].startswith("multipart/form-data")
    body = sent.read()
    assert b'name="title"' in body
    assert body.count(b'name="tags"') == 2
    assert b"%PDF-1.7 synthetic" in body


class _Chunks(httpx2.AsyncByteStream):
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks

    async def __aiter__(self):  # type: ignore[no-untyped-def]
        for chunk in self.chunks:
            yield chunk


async def test_stream_yields_lines_across_chunks() -> None:
    body = _Chunks(b"data: a", b"bc\r\n\r\ndata: ", b"\xc3", b"\xa4\nlast")
    client = _client(lambda r: httpx2.Response(200, stream=body))
    async with client.stream(
        "POST", "http://paperless:8000/v1/chat", json_body={"stream": True}
    ) as response:
        assert response.status_code == 200
        lines = [line async for line in response.lines]
    assert lines == ["data: abc", "", "data: ä", "last"]
    assert seen[0].headers["host"] == "paperless:8000"
    assert str(seen[0].url) == "http://172.18.0.5:8000/v1/chat"


async def test_stream_limits_the_size_and_reads_error_bodies() -> None:
    client = _client(lambda r: httpx2.Response(500, stream=_Chunks(b"x" * 600, b"y" * 600)))
    async with client.stream("POST", "http://paperless:8000/v1", max_bytes=1000) as response:
        assert response.status_code == 500
        with pytest.raises(OutboundError) as caught:
            await response.read()
    assert caught.value.code is OutboundErrorCode.INVALID_RESPONSE
    client = _client(lambda r: httpx2.Response(400, content=b"line\n" * 100))
    async with client.stream("POST", "http://paperless:8000/v1") as response:
        assert await response.read(limit=12) == b"line\nline\nli"


async def test_stream_errors() -> None:
    with pytest.raises(OutboundError) as caught:
        async with _client(lambda r: httpx2.Response(200)).stream("GET", "http://public.example/"):
            pass  # pragma: no cover
    assert caught.value.code is OutboundErrorCode.HTTPS_REQUIRED  # checked before any contact
    assert seen == []

    def broken(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadError("reset")

    with pytest.raises(OutboundError) as caught:
        async with _client(broken).stream("POST", "http://paperless:8000/v1"):
            pass  # pragma: no cover
    assert caught.value.code is OutboundErrorCode.CONNECTION_LOST

    client = _client(lambda r: httpx2.Response(301, headers={"Location": "/x"}))
    with pytest.raises(OutboundError) as caught:
        async with client.stream("POST", "http://paperless:8000/v1"):
            pass  # pragma: no cover
    assert caught.value.code is OutboundErrorCode.INVALID_RESPONSE


async def test_stream_deadline_covers_the_whole_exchange() -> None:
    import asyncio

    client = _client(lambda r: httpx2.Response(200, content=b"a\nb\n"), timeout=0.05)

    async def slow_reader() -> None:
        async with client.stream("POST", "http://paperless:8000/v1") as response:
            async for _ in response.lines:
                await asyncio.sleep(0.2)

    with pytest.raises(OutboundError) as caught:
        await slow_reader()
    assert caught.value.code is OutboundErrorCode.TIMEOUT
