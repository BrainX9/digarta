"""Upload to Paperless-ngx, task parsing and checksum search (#29)."""

import json
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx2
import pytest

from digarta.documents.metadata import RevisionContent
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import Allowlist
from digarta.paperless.api import PaperlessError
from digarta.paperless.upload import (
    TaskState,
    TaskStatus,
    UploadError,
    UploadOutcome,
    find_by_checksum,
    form_fields,
    get_task,
    parse_task,
    upload,
)

INSTANCE = uuid.UUID("01a23900-0000-7000-8000-000000000001")
TASK = "0f3b1c2d-1111-4222-8333-444455556666"


async def _resolve(host: str, port: int) -> Sequence[str]:
    return ["172.18.0.5"]


def _client(
    handler: Callable[[httpx2.Request], httpx2.Response], allowlist: Allowlist | None = None
) -> OutboundClient:
    return OutboundClient(
        allowlist=allowlist or Allowlist.parse(["paperless"]),
        timeout_seconds=5,
        resolver=_resolve,
        transport=httpx2.MockTransport(handler),
    )


def _content(**fields: object) -> RevisionContent:
    return RevisionContent.model_validate(
        {"instance_id": str(INSTANCE), "title": " Rechnung​ ", **fields}
    )


def test_form_fields() -> None:
    assert form_fields(_content()) == {"title": "Rechnung"}
    full = form_fields(
        _content(
            created="2026-11-30",
            correspondent=1,
            document_type=2,
            tags=[4, 3],
            archive_serial_number=0,
            custom_fields=[{"field": 6, "value": "EUR12.50"}, {"field": 5, "value": None}],
        )
    )
    assert full == {
        "title": "Rechnung",
        "created": "2026-11-30T00:00:00",
        "correspondent": "1",
        "document_type": "2",
        "tags": ["3", "4"],
        "archive_serial_number": "0",
        "custom_fields": '{"5": null, "6": "EUR12.50"}',
    }


@pytest.fixture
def pdf(tmp_path: Path) -> Path:
    path = tmp_path / "doc.pdf"
    path.write_bytes(b"%PDF-1.7 synthetic")
    return path


async def test_upload_returns_the_task(pdf: Path) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, content=json.dumps(TASK))

    task = await upload(
        _client(handler), "http://paperless/sub", "tok", pdf, "x.pdf", _content(tags=[3])
    )
    assert task == TASK
    sent = requests[0]
    assert (sent.method, sent.url.path) == ("POST", "/sub/api/documents/post_document/")
    assert sent.headers["authorization"] == "Token tok"
    body = sent.read()
    assert b'filename="x.pdf"' in body
    assert b"%PDF-1.7 synthetic" in body


@pytest.mark.parametrize(
    ("response", "outcome", "code"),
    [
        (
            httpx2.Response(400, content=b'{"tags": ["bad"]}'),
            UploadOutcome.REJECTED,
            "paperless_rejected",
        ),
        (httpx2.Response(413), UploadOutcome.REJECTED, "paperless_rejected"),
        (httpx2.Response(401), UploadOutcome.REJECTED, "token_rejected"),
        (httpx2.Response(403), UploadOutcome.REJECTED, "token_rejected"),
        (httpx2.Response(500), UploadOutcome.UNCLEAR, "invalid_response"),
        (httpx2.Response(200, content=b"not json"), UploadOutcome.UNCLEAR, "invalid_response"),
        (httpx2.Response(200, content=b'"../../etc"'), UploadOutcome.UNCLEAR, "invalid_response"),
        (httpx2.Response(200, content=b"42"), UploadOutcome.UNCLEAR, "invalid_response"),
    ],
)
async def test_upload_answers(
    pdf: Path, response: httpx2.Response, outcome: UploadOutcome, code: str
) -> None:
    with pytest.raises(UploadError) as caught:
        await upload(_client(lambda r: response), "http://paperless", "t", pdf, "x.pdf", _content())
    assert (caught.value.outcome, caught.value.code) == (outcome, code)


def _raise(exc: Exception) -> Callable[[httpx2.Request], httpx2.Response]:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise exc

    return handler


@pytest.mark.parametrize(
    ("exc", "outcome", "code"),
    [
        (httpx2.ConnectError("refused"), UploadOutcome.NOT_SENT, "unreachable"),
        (httpx2.ConnectTimeout("slow"), UploadOutcome.NOT_SENT, "unreachable"),
        (httpx2.ReadTimeout("slow"), UploadOutcome.UNCLEAR, "timeout"),
        (httpx2.WriteError("broken"), UploadOutcome.UNCLEAR, "connection_lost"),
        (httpx2.RemoteProtocolError("bad"), UploadOutcome.UNCLEAR, "invalid_response"),
    ],
)
async def test_upload_network_errors(
    pdf: Path, exc: Exception, outcome: UploadOutcome, code: str
) -> None:
    with pytest.raises(UploadError) as caught:
        await upload(_client(_raise(exc)), "http://paperless", "t", pdf, "x.pdf", _content())
    assert (caught.value.outcome, caught.value.code) == (outcome, code)


async def test_blocked_target_is_not_sent(pdf: Path) -> None:
    with pytest.raises(UploadError) as caught:
        await upload(
            _client(_raise(AssertionError("sent")), Allowlist()),
            "http://paperless",
            "t",
            pdf,
            "x.pdf",
            _content(),
        )
    assert (caught.value.outcome, caught.value.code) == (UploadOutcome.NOT_SENT, "target_blocked")


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ([], None),
        ({"results": []}, None),
        ([{"status": "pending"}], TaskState(TaskStatus.PENDING)),
        ([{"status": "STARTED", "result_data": None}], TaskState(TaskStatus.STARTED)),
        (
            [{"status": "success", "result_data": {"document_id": 7}}],
            TaskState(TaskStatus.SUCCESS, document_id=7),
        ),
        (
            {"results": [{"status": "failure", "result_data": {"duplicate_of": 3}}]},
            TaskState(TaskStatus.FAILURE, duplicate_of=3),
        ),
        (
            [{"status": "failure", "result_data": {"document_id": True, "duplicate_of": -1}}],
            TaskState(TaskStatus.FAILURE),
        ),
        ([{"status": "revoked"}], TaskState(TaskStatus.REVOKED)),
    ],
)
def test_parse_task(body: object, expected: TaskState | None) -> None:
    assert parse_task(body) == expected


@pytest.mark.parametrize("body", [{"results": None}, "x", [1], [{"status": "unknown"}], [{}]])
def test_parse_task_rejects_garbage(body: object) -> None:
    with pytest.raises(PaperlessError):
        parse_task(body)


async def test_get_task_queries_by_id() -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(
            200, content=json.dumps([{"status": "success", "result_data": {"document_id": 5}}])
        )

    assert await get_task(_client(handler), "http://paperless", "t", TASK) == TaskState(
        TaskStatus.SUCCESS, document_id=5
    )
    assert requests[0].url.params["task_id"] == TASK


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"count": 1, "results": [{"id": 12}]}, 12),
        ({"count": 0, "results": []}, None),
        ({"results": ["x"]}, None),
        ({"results": [{"id": "12"}]}, None),
    ],
)
async def test_find_by_checksum(body: object, expected: int | None) -> None:
    requests: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(200, content=json.dumps(body))

    assert await find_by_checksum(_client(handler), "http://paperless", "t", "ab" * 32) == expected
    assert requests[0].url.params["checksum__iexact"] == "ab" * 32


async def test_find_by_checksum_rejects_garbage() -> None:
    with pytest.raises(PaperlessError):
        await find_by_checksum(
            _client(lambda r: httpx2.Response(200, content=b"[]")),
            "http://paperless",
            "t",
            "ab" * 32,
        )
