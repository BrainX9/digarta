"""File type detection from content only; client file names and content types are ignored."""

import re
from email.parser import BytesHeaderParser
from email.policy import compat32
from typing import Final

from digarta.storage.layout import FileKind

# Number of leading bytes inspected (PDF allows junk before the header within 1024 bytes).
HEAD_BYTES: Final = 64 * 1024
_PDF_HEADER: Final = re.compile(rb"%PDF-[12]\.\d")
_PDF_SEARCH_WINDOW: Final = 1024
# RFC 5322 field name: printable US-ASCII except colon, followed by a colon.
_HEADER_LINE: Final = re.compile(rb"^[!-9;-~]+:")


class UnsupportedFileTypeError(ValueError):
    """Neither a PDF nor an e-mail message."""


def detect_kind(head: bytes) -> FileKind:
    if _PDF_HEADER.search(head[:_PDF_SEARCH_WINDOW]):
        return FileKind.PDF
    if _looks_like_email(head):
        return FileKind.EML
    msg = "unsupported file type"
    raise UnsupportedFileTypeError(msg)


def _looks_like_email(head: bytes) -> bool:
    if not head or b"\x00" in head or not _HEADER_LINE.match(head):
        return False
    headers = BytesHeaderParser(policy=compat32).parsebytes(head)
    if headers.defects:
        return False
    return "From" in headers and ("Date" in headers or "Subject" in headers)
