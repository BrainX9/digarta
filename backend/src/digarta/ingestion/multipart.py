"""Streaming ``multipart/form-data`` with exactly one file field.

Starlette's ``request.form()`` spools files above 1 MB to ``/tmp``, which is a RAM-backed
tmpfs in the container. This parser forwards the file part chunk by chunk instead, so an
upload never has to fit into memory or ``/tmp``.
"""

from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Final

from python_multipart import MultipartParser
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import parse_options_header

FILE_FIELD: Final = "file"
MAX_HEADER_COUNT: Final = 4
MAX_HEADER_SIZE: Final = 2048


@dataclass(frozen=True)
class _Headers:
    headers: dict[bytes, bytes]


@dataclass(frozen=True)
class _Data:
    data: bytes


class _PartEnd:
    pass


class _End:
    pass


type _Event = _Headers | _Data | _PartEnd | _End


class MalformedUploadError(ValueError):
    """The request is not a well-formed multipart upload with exactly one ``file`` field."""


def boundary_of(content_type: str | None) -> bytes:
    media_type, options = parse_options_header(content_type or "")
    boundary = options.get(b"boundary", b"")
    if media_type != b"multipart/form-data" or not 1 <= len(boundary) <= 70:
        msg = "expected multipart/form-data with a boundary"
        raise MalformedUploadError(msg)
    return boundary


class FileUpload:
    """Pull-based view on the single file part of a streamed multipart body."""

    def __init__(self, body: AsyncIterator[bytes], content_type: str | None) -> None:
        self._body = body
        self._events: deque[_Event] = deque()
        self._field = bytearray()
        self._value = bytearray()
        self._headers: dict[bytes, bytes] = {}
        self._ended = False
        self._parser = MultipartParser(
            boundary_of(content_type),
            {
                "on_part_begin": self._part_begin,
                "on_header_field": lambda data, start, end: self._field.extend(data[start:end]),
                "on_header_value": lambda data, start, end: self._value.extend(data[start:end]),
                "on_header_end": self._header_end,
                "on_headers_finished": lambda: self._events.append(_Headers(self._headers)),
                "on_part_data": lambda data, start, end: self._events.append(
                    _Data(bytes(data[start:end]))
                ),
                "on_part_end": lambda: self._events.append(_PartEnd()),
                "on_end": self._end,
            },
            max_header_count=MAX_HEADER_COUNT,
            max_header_size=MAX_HEADER_SIZE,
        )
        self._stream = self._pump()
        self.filename: str | None = None

    def _part_begin(self) -> None:
        self._headers = {}

    def _header_end(self) -> None:
        self._headers[bytes(self._field).lower()] = bytes(self._value)
        self._field.clear()
        self._value.clear()

    def _end(self) -> None:
        self._ended = True
        self._events.append(_End())

    async def _pump(self) -> AsyncIterator[_Event]:
        try:
            async for chunk in self._body:
                self._parser.write(chunk)
                while self._events:
                    yield self._events.popleft()
        except MultipartParseError as exc:
            msg = "malformed multipart body"
            raise MalformedUploadError(msg) from exc
        # Every event is emitted while writing; the body ending without the closing
        # boundary means the upload was cut off.
        if not self._ended:
            msg = "truncated multipart body"
            raise MalformedUploadError(msg)

    async def _next(self) -> _Event:
        # Never exhausted while a caller still expects events: the stream either ends with
        # ``_End`` (after which no one asks again) or raises ``MalformedUploadError``.
        return await anext(self._stream)

    async def open(self) -> None:
        """Read up to the headers of the first part, which must be the ``file`` field."""
        event = await self._next()
        if not isinstance(event, _Headers):
            msg = "missing file field"
            raise MalformedUploadError(msg)
        disposition_type, options = parse_options_header(event.headers.get(b"content-disposition"))
        if disposition_type != b"form-data" or options.get(b"name") != FILE_FIELD.encode():
            msg = "the first part must be the file field"
            raise MalformedUploadError(msg)
        if b"filename" not in options:
            msg = "the file field carries no file"
            raise MalformedUploadError(msg)
        self.filename = options[b"filename"].decode("utf-8", errors="replace")

    async def chunks(self) -> AsyncIterator[bytes]:
        """The file content; afterwards the body must end without further parts."""
        while True:
            match await self._next():
                case _Data(data=data):
                    yield data
                case _PartEnd():
                    break
                case _:
                    msg = "unexpected multipart structure"
                    raise MalformedUploadError(msg)
        if not isinstance(await self._next(), _End):
            msg = "only one file field is allowed"
            raise MalformedUploadError(msg)
