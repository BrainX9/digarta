"""Streaming multipart parsing: exactly one ``file`` field, malformed bodies rejected."""

from collections.abc import AsyncIterator

import pytest

from digarta.ingestion.detect import HEAD_BYTES
from digarta.ingestion.filenames import sanitize_filename
from digarta.ingestion.multipart import FileUpload, MalformedUploadError, _Headers, boundary_of
from digarta.ingestion.upload import _split_head

BOUNDARY = "----digartaTestBoundary7"
CONTENT_TYPE = f"multipart/form-data; boundary={BOUNDARY}"


def part(name: str, content: bytes, filename: str | None = "a.pdf") -> bytes:
    disposition = f'form-data; name="{name}"'
    if filename is not None:
        disposition += f'; filename="{filename}"'
    return (
        (
            f"--{BOUNDARY}\r\nContent-Disposition: {disposition}\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        + content
        + b"\r\n"
    )


def body(*parts: bytes, close: bool = True) -> bytes:
    return b"".join(parts) + (f"--{BOUNDARY}--\r\n".encode() if close else b"")


async def _stream(data: bytes, size: int = 7) -> AsyncIterator[bytes]:
    for i in range(0, len(data), size):
        yield data[i : i + size]


async def read(data: bytes, content_type: str = CONTENT_TYPE) -> tuple[str | None, bytes]:
    upload = FileUpload(_stream(data), content_type)
    await upload.open()
    content = b"".join([chunk async for chunk in upload.chunks()])
    return upload.filename, content


async def test_single_file_is_streamed() -> None:
    content = b"%PDF-1.7\r\n--not-a-boundary\r\n" + bytes(range(256)) * 40
    filename, received = await read(body(part("file", content, "Rechnung März.pdf")))
    assert received == content
    assert filename == "Rechnung März.pdf"


async def test_preamble_is_rejected() -> None:
    # Browsers and Shortcuts never send a preamble; the parser is strict about it.
    with pytest.raises(MalformedUploadError):
        await read(b"preamble\r\n" + body(part("file", b"%PDF-1.7")))


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "application/pdf",
        "multipart/form-data",
        "multipart/mixed; boundary=abc",
        "multipart/form-data; boundary=" + "x" * 71,
    ],
)
def test_content_type_must_be_form_data_with_boundary(content_type: str | None) -> None:
    with pytest.raises(MalformedUploadError):
        boundary_of(content_type)


@pytest.mark.parametrize(
    "data",
    [
        body(),  # no parts at all
        body(part("other", b"x")),  # wrong field name
        body(part("file", b"x", filename=None)),  # a plain form field, not a file
        body(part("file", b"%PDF-1.7"), part("file", b"%PDF-1.7")),  # two files
        body(part("file", b"%PDF-1.7"), part("note", b"x", filename=None)),  # extra field
        body(part("file", b"%PDF-1.7"), close=False),  # truncated: no closing boundary
        part("file", b"%PDF-1.7")[:40],  # truncated inside the headers
        b"garbage without any boundary",
        f"--{BOUNDARY}\r\nBroken Header Line\r\n\r\nx\r\n--{BOUNDARY}--\r\n".encode(),
        (  # more part headers than allowed
            f"--{BOUNDARY}\r\n".encode()
            + b"".join(f"X-H{i}: v\r\n".encode() for i in range(10))
            + f'Content-Disposition: form-data; name="file"; filename="a"\r\n\r\nx\r\n'
            f"--{BOUNDARY}--\r\n".encode()
        ),
        (  # oversized header
            f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="{"a" * 5000}"'
            f"\r\n\r\nx\r\n--{BOUNDARY}--\r\n".encode()
        ),
    ],
)
async def test_malformed_bodies_are_rejected(data: bytes) -> None:
    with pytest.raises(MalformedUploadError):
        await read(data)


async def test_unexpected_event_inside_file_part() -> None:
    upload = FileUpload(_stream(b""), CONTENT_TYPE)

    async def events() -> AsyncIterator[object]:
        yield _Headers({})

    upload._stream = events()  # type: ignore[assignment]
    with pytest.raises(MalformedUploadError, match="unexpected"):
        _ = [chunk async for chunk in upload.chunks()]


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Rechnung.pdf", "Rechnung.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\x\\scan.pdf", "scan.pdf"),
        ("a\x00b\x1f\u202ec.pdf", "abc.pdf"),  # control and bidi override characters
        ("Ma\u0308rz.pdf", "März.pdf"),  # NFC normalisation
        ("  spaced.pdf  ", "spaced.pdf"),
        ("x" * 300 + ".pdf", "x" * 255),
        ("", None),
        ("..", None),
        ("dir/", None),
        (None, None),
    ],
)
def test_sanitize_filename(name: str | None, expected: str | None) -> None:
    assert sanitize_filename(name) == expected


async def test_event_stream_finishes_after_the_closing_boundary() -> None:
    upload = FileUpload(_stream(body(part("file", b"%PDF-1.7"))), CONTENT_TYPE)
    events = [event async for event in upload._stream]
    assert type(events[-1]).__name__ == "_End"


async def test_split_head_keeps_every_chunk() -> None:
    chunks = [b"%PDF-1.7\n", b"a" * HEAD_BYTES, b"b" * 10, b"c" * 10]
    head, everything = await _split_head(_iter(chunks))
    assert head == chunks[0] + chunks[1]
    assert b"".join([c async for c in everything]) == b"".join(chunks)


async def _iter(chunks: list[bytes]) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk
