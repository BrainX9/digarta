"""Reading Paperless-ngx metadata lists (#27): validation, paging, limits."""

import json
from collections.abc import Callable, Sequence

import httpx2
import pytest

from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.paperless import metadata
from digarta.paperless.api import PaperlessError
from digarta.paperless.metadata import MetadataKind, fetch_all, fetch_kind, parse_item

K = MetadataKind


async def _resolve(host: str, port: int) -> Sequence[str]:
    return ["172.18.0.5"]


def _client(handler: Callable[[httpx2.Request], httpx2.Response]) -> OutboundClient:
    return OutboundClient(
        allowlist=Allowlist.parse(["paperless"]),
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(handler),
    )


def _page(results: Sequence[object], count: int | None = None, **extra: object) -> httpx2.Response:
    body = {"count": len(results) if count is None else count, "results": results, **extra}
    return httpx2.Response(200, headers={"X-Version": "3.5.1"}, content=json.dumps(body))


@pytest.mark.parametrize(
    ("kind", "raw", "expected"),
    [
        (K.CORRESPONDENT, {"id": 3, "name": " ACME​ GmbH\n"}, (3, "ACME GmbH", {})),
        (K.DOCUMENT_TYPE, {"id": 1, "name": "Invoice", "match": "x"}, (1, "Invoice", {})),
        (
            K.TAG,
            {"id": 7, "name": "Inbox", "color": "#a6cee3", "is_inbox_tag": True, "parent": 2},
            (7, "Inbox", {"color": "#a6cee3", "is_inbox_tag": True, "parent": 2}),
        ),
        (
            K.TAG,
            {"id": 8, "name": "x", "color": "red;", "is_inbox_tag": "yes", "parent": True},
            (8, "x", {"color": None, "is_inbox_tag": False, "parent": None}),
        ),
        (
            K.CUSTOM_FIELD,
            {"id": 4, "name": "Amount", "data_type": "monetary", "extra_data": {}},
            (4, "Amount", {"data_type": "monetary"}),
        ),
        (
            K.CUSTOM_FIELD,
            {
                "id": 4,
                "name": "A",
                "data_type": "monetary",
                "extra_data": {"default_currency": "CHF"},
            },
            (4, "A", {"data_type": "monetary", "default_currency": "CHF"}),
        ),
        (
            K.CUSTOM_FIELD,
            {
                "id": 4,
                "name": "A",
                "data_type": "monetary",
                "extra_data": {"default_currency": "€"},
            },
            (4, "A", {"data_type": "monetary"}),
        ),
        (
            K.CUSTOM_FIELD,
            {
                "id": 5,
                "name": "Status",
                "data_type": "select",
                "extra_data": {
                    "select_options": [
                        {"id": "a1", "label": "Open"},
                        {"id": "", "label": "empty id"},
                        {"id": 3, "label": "number id"},
                        "plain string",
                        {"id": "b2", "label": " Paid\x00 "},
                    ]
                },
            },
            (
                5,
                "Status",
                {
                    "data_type": "select",
                    "select_options": [
                        {"id": "a1", "label": "Open"},
                        {"id": "b2", "label": "Paid"},
                    ],
                },
            ),
        ),
        (
            K.CUSTOM_FIELD,
            {"id": 6, "name": "S", "data_type": "select", "extra_data": None},
            (6, "S", {"data_type": "select", "select_options": []}),
        ),
    ],
)
def test_valid_entries(
    kind: MetadataKind, raw: object, expected: tuple[int, str, dict[str, object]]
) -> None:
    item = parse_item(kind, raw)
    assert item is not None
    assert (item.paperless_id, item.name, item.details) == expected


def test_long_names_and_many_options_are_cut() -> None:
    options = [{"id": str(i), "label": "o"} for i in range(600)]
    item = parse_item(
        K.CUSTOM_FIELD,
        {
            "id": 1,
            "name": "n" * 300,
            "data_type": "select",
            "extra_data": {"select_options": options},
        },
    )
    assert item is not None
    assert len(item.name) == 128
    assert len(item.details["select_options"]) == 500  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kind", "raw"),
    [
        (K.TAG, "not an object"),
        (K.TAG, {"name": "no id"}),
        (K.TAG, {"id": 0, "name": "zero"}),
        (K.TAG, {"id": -1, "name": "negative"}),
        (K.TAG, {"id": True, "name": "bool"}),
        (K.TAG, {"id": "1", "name": "string id"}),
        (K.TAG, {"id": 2**63, "name": "too big"}),
        (K.TAG, {"id": 1, "name": None}),
        (K.TAG, {"id": 1, "name": "\x00\x01 "}),
        (K.CUSTOM_FIELD, {"id": 1, "name": "x", "data_type": "unknown"}),
        (K.CUSTOM_FIELD, {"id": 1, "name": "x"}),
    ],
)
def test_invalid_entries(kind: MetadataKind, raw: object) -> None:
    assert parse_item(kind, raw) is None


async def test_pages_are_built_by_digarta() -> None:
    requests: list[httpx2.Request] = []
    tags = [{"id": i, "name": f"t{i}"} for i in range(1, 251)]

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        page = int(request.url.params["page"])
        chunk = tags[(page - 1) * 100 : page * 100]
        return _page(chunk, count=250, next="http://169.254.169.254/evil")

    result = await fetch_kind(_client(handler), "http://paperless/sub", "t", K.TAG)
    assert len(result.items) == 250
    assert [r.url.path for r in requests] == ["/sub/api/tags/"] * 3
    assert [r.url.params["page"] for r in requests] == ["1", "2", "3"]
    assert {r.url.params["page_size"] for r in requests} == {"100"}
    assert {r.url.host for r in requests} == {"172.18.0.5"}


async def test_server_page_size_smaller_than_requested() -> None:
    """Paperless-ngx may ignore ``page_size`` (seen on a real instance: 25 per page)."""
    tags = [{"id": i, "name": f"t{i}"} for i in range(1, 61)]

    def handler(request: httpx2.Request) -> httpx2.Response:
        page = int(request.url.params["page"])
        return _page(tags[(page - 1) * 25 : page * 25], count=60)

    result = await fetch_kind(_client(handler), "http://paperless", "t", K.TAG)
    assert len(result.items) == 60


async def test_ignored_page_parameters_are_reported() -> None:
    """A proxy that drops the query string makes every page the first one."""
    tags = [{"id": i, "name": f"t{i}"} for i in range(1, 26)]

    def handler(request: httpx2.Request) -> httpx2.Response:
        return _page(tags, count=60)

    with pytest.raises(PaperlessError) as caught:
        await fetch_kind(_client(handler), "http://paperless", "t", K.TAG)
    assert caught.value.code == "pagination_ignored"


async def test_duplicates_and_invalid_entries() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return _page([{"id": 1, "name": "a"}, {"id": 1, "name": "again"}, {"id": "x"}])

    result = await fetch_kind(_client(handler), "http://paperless", "t", K.CORRESPONDENT)
    assert [(i.paperless_id, i.name) for i in result.items] == [(1, "a")]
    assert result.skipped == 1


async def test_stops_when_a_page_is_empty_although_count_is_larger() -> None:
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return _page(
            [] if calls > 1 else [{"id": i, "name": "x"} for i in range(1, 101)], count=500
        )

    result = await fetch_kind(_client(handler), "http://paperless", "t", K.TAG)
    assert (len(result.items), calls) == (100, 2)


async def test_limit_per_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metadata, "MAX_ITEMS_PER_KIND", 150)
    calls = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        page = int(request.url.params["page"])
        return _page(
            [{"id": (page - 1) * 100 + i, "name": "x"} for i in range(1, 101)], count=10_000
        )

    result = await fetch_kind(_client(handler), "http://paperless", "t", K.TAG)
    assert (len(result.items), result.truncated, calls) == (150, True, 2)


async def test_limit_reached_exactly_at_a_page_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metadata, "MAX_ITEMS_PER_KIND", 100)

    def handler(request: httpx2.Request) -> httpx2.Response:
        return _page([{"id": i, "name": "x"} for i in range(1, 101)], count=10_000)

    result = await fetch_kind(_client(handler), "http://paperless", "t", K.TAG)
    assert (len(result.items), result.truncated) == (100, True)


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (httpx2.Response(200, content=b"[]"), "invalid_response"),
        (httpx2.Response(200, content=b'{"results": []}'), "invalid_response"),
        (httpx2.Response(200, content=b'{"count": true, "results": []}'), "invalid_response"),
        (httpx2.Response(200, content=b'{"count": 1, "results": {}}'), "invalid_response"),
        (httpx2.Response(401), "token_rejected"),
        (httpx2.Response(404), "invalid_response"),
        (httpx2.Response(406), "unsupported_version"),
        (httpx2.Response(500), "invalid_response"),
        (httpx2.Response(200, content=b"not json"), "invalid_response"),
    ],
)
async def test_errors(response: httpx2.Response, code: str) -> None:
    with pytest.raises(PaperlessError) as caught:
        await fetch_kind(_client(lambda r: response), "http://paperless", "t", K.TAG)
    assert caught.value.code == code


async def test_fetch_all_reads_every_kind() -> None:
    paths: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("custom_fields/"):
            return _page([{"id": 1, "name": "f", "data_type": "bogus"}])
        return _page([{"id": 1, "name": "x"}])

    result = await fetch_all(_client(handler), "http://paperless", "t")
    assert paths == [
        "/api/correspondents/",
        "/api/document_types/",
        "/api/tags/",
        "/api/custom_fields/",
    ]
    assert [i.kind for i in result.items] == [K.CORRESPONDENT, K.DOCUMENT_TYPE, K.TAG]
    assert (result.skipped, result.truncated) == (1, False)


async def test_a_list_the_user_may_not_read_is_empty() -> None:
    result = await fetch_kind(
        _client(lambda r: httpx2.Response(403)), "http://paperless", "t", K.CUSTOM_FIELD
    )
    assert (result.items, result.denied) == ([], True)
