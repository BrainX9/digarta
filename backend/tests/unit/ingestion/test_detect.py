"""Content-based file type detection with synthetic and hostile samples."""

import pytest

from digarta.ingestion.detect import UnsupportedFileTypeError, detect_kind
from digarta.storage.layout import FileKind

EML = (
    b"From: Alice Example <alice@example.org>\r\n"
    b"To: bob@example.org\r\n"
    b"Subject: Invoice 2026-001\r\n"
    b"Date: Wed, 02 Dec 2026 09:00:00 +0100\r\n"
    b"MIME-Version: 1.0\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n"
    b"\r\n"
    b"Synthetic test message.\r\n"
)


@pytest.mark.parametrize(
    "head",
    [
        b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj",
        b"%PDF-2.0\n",
        b"%PDF-1.4",
        b"\xef\xbb\xbfjunk before the header\n%PDF-1.5\n",  # allowed within 1024 bytes
        b" " * 1000 + b"%PDF-1.3",
    ],
)
def test_pdf_is_detected(head: bytes) -> None:
    assert detect_kind(head) is FileKind.PDF


@pytest.mark.parametrize(
    "head",
    [
        EML,
        b"From: a@example.org\nSubject: only LF line endings\n\nbody",
        b"Return-Path: <a@example.org>\r\nFrom: a@example.org\r\nDate: Wed, 2 Dec 2026\r\n\r\n",
    ],
)
def test_email_is_detected(head: bytes) -> None:
    assert detect_kind(head) is FileKind.EML


@pytest.mark.parametrize(
    "head",
    [
        b"",
        b" " * 1020 + b"%PDF-1.7",  # header starts after the 1024-byte window
        b"%PDF-\n",  # no version
        b"%PDF-3.0\n",  # unknown major version
        b"PK\x03\x04" + b"\x00" * 2000 + b"%PDF-1.7",  # ZIP polyglot with a late PDF header
        b"<!DOCTYPE html><html><script>alert(1)</script></html>",
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
        b"#!/bin/sh\nrm -rf /\n",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 100,
        b"\x7fELF\x02\x01\x01" + b"\x00" * 100,
        EML.replace(b"Synthetic", b"Syn\x00thetic"),  # NUL byte
        b"From: a@example.org\r\n\r\n",  # neither Date nor Subject
        b"Subject: no sender\r\nDate: Wed, 2 Dec 2026\r\n\r\n",
        b"From a@example.org Wed Dec  2 09:00:00 2026\nSubject: mbox line\n\n",
        b"Hello: world\r\nthis is not a header line\r\n",
    ],
)
def test_other_content_is_rejected(head: bytes) -> None:
    with pytest.raises(UnsupportedFileTypeError):
        detect_kind(head)
