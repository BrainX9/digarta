"""E-mail parsing for the sandbox (#22, ADR-0010). Runs only inside the restricted subprocess.

The message is untrusted. Its structure is bounded (parts, depth, decoded sizes), HTML is
reduced to plain text (no markup, scripts or remote content survive), and header values are
decoded and stripped of control characters. Nothing is ever fetched from the network.
"""

import hashlib
import unicodedata
from dataclasses import dataclass, field
from email import policy
from email.message import EmailMessage, Message, MIMEPart
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Final, cast

from digarta.ingestion.detect import HEAD_BYTES, UnsupportedFileTypeError, detect_kind
from digarta.ingestion.filenames import sanitize_filename
from digarta.storage.layout import FileKind

MAX_PARTS: Final = 200
MAX_DEPTH: Final = 10
MAX_HEADER_LENGTH: Final = 500
HEADER_FIELDS: Final = ("From", "To", "Cc", "Date", "Subject")


class EmailError(Exception):
    """A permanent problem with the message; ``code`` is a document error code."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _TextOnly(HTMLParser):
    """Keeps text content and line structure; drops every tag, attribute and script."""

    _SKIP: Final = frozenset({"script", "style", "head", "title", "template", "noscript"})
    _BREAKS: Final = frozenset(
        {"br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "blockquote"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self._BREAKS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextOnly()
    parser.feed(html)
    parser.close()
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    text = "\n".join(lines)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def clean_text(text: str) -> str:
    """Remove control and format characters except line breaks and tabs."""
    return "".join(
        char
        for char in unicodedata.normalize("NFC", text)
        if char in "\n\t" or not unicodedata.category(char).startswith("C")
    )


def _header(message: Message, name: str) -> str:
    try:
        value = message.get(name)
    except ValueError, TypeError, IndexError:  # malformed encoded words
        value = None
    if value is None:
        return ""
    return " ".join(clean_text(str(value)).split())[:MAX_HEADER_LENGTH]


@dataclass
class Attachment:
    position: int
    filename: str | None
    content_type: str
    size_bytes: int
    sha256: str
    supported: bool
    path: str | None = None  # written only for supported (PDF) attachments


@dataclass
class ParsedEmail:
    headers: dict[str, str]
    body: str
    attachments: list[Attachment] = field(default_factory=list)


@dataclass
class _Budget:
    max_attachment_bytes: int
    max_total_bytes: int
    parts: int = 0
    total_bytes: int = 0

    def count_part(self) -> None:
        self.parts += 1
        if self.parts > MAX_PARTS:
            raise EmailError("email_too_complex")

    def count_bytes(self, size: int) -> None:
        self.total_bytes += size
        if size > self.max_attachment_bytes or self.total_bytes > self.max_total_bytes:
            raise EmailError("email_too_complex")


def parse_email(
    path: Path, work_dir: Path, *, max_attachment_bytes: int, max_total_bytes: int
) -> ParsedEmail:
    """Parse ``path``; PDF attachments are written to ``work_dir/attachment-<n>.pdf``."""
    try:
        with path.open("rb") as handle:
            message = BytesParser(policy=policy.default).parse(handle)
    except ValueError, TypeError, IndexError, LookupError, RecursionError:
        raise EmailError("email_invalid") from None
    if not isinstance(message, EmailMessage) or not message.keys():
        raise EmailError("email_invalid")
    budget = _Budget(max_attachment_bytes, max_total_bytes)
    parsed = ParsedEmail(headers=_headers(message), body="")
    parsed.body = _walk_message(message, parsed, budget, work_dir, depth=0)
    return parsed


def _headers(message: Message) -> dict[str, str]:
    return {name: value for name in HEADER_FIELDS if (value := _header(message, name))}


def _walk_message(
    message: EmailMessage, parsed: ParsedEmail, budget: _Budget, work_dir: Path, *, depth: int
) -> str:
    """Body text of ``message``; collects attachments and appends forwarded messages."""
    if depth > MAX_DEPTH:
        raise EmailError("email_too_complex")
    body_part = message.get_body(preferencelist=("plain", "html"))
    body = _body_text(body_part) if body_part is not None else ""
    forwarded: list[str] = []
    for part in _leaves(message, budget, depth):
        if part is body_part:
            continue
        if part.get_content_type() == "message/rfc822":
            inner = _inner_message(part)
            if inner is not None:
                text = _walk_message(inner, parsed, budget, work_dir, depth=depth + 1)
                forwarded.append(_forwarded_block(inner, text))
            continue
        if _is_attachment(part):
            _collect_attachment(part, parsed, budget, work_dir)
    return "\n\n".join([body, *forwarded]).strip()


def _leaves(message: Message, budget: _Budget, depth: int) -> list[EmailMessage]:
    """All non-multipart parts below ``message`` (forwarded messages are not entered here)."""
    leaves: list[EmailMessage] = []
    stack: list[tuple[Message, int]] = [(message, depth)]
    while stack:
        part, level = stack.pop()
        budget.count_part()
        if level > MAX_DEPTH:
            raise EmailError("email_too_complex")
        if part.is_multipart() and part.get_content_type() != "message/rfc822":
            payload = part.get_payload()
            children = (
                [c for c in payload if isinstance(c, Message)] if isinstance(payload, list) else []
            )
            stack.extend((child, level + 1) for child in reversed(children))
        else:  # parsed with policy.default: every part is an EmailMessage
            leaves.append(cast(EmailMessage, part))
    return leaves


def _inner_message(part: EmailMessage) -> EmailMessage | None:
    payload = part.get_payload()
    inner = payload[0] if isinstance(payload, list) and payload else None
    return inner if isinstance(inner, EmailMessage) else None


def _forwarded_block(inner: EmailMessage, text: str) -> str:
    headers = "\n".join(f"{name}: {value}" for name, value in _headers(inner).items())
    quoted = "\n".join(f"> {line}" if line else ">" for line in text.splitlines())
    return f"---------- Forwarded message ----------\n{headers}\n\n{quoted}".rstrip()


def _body_text(part: MIMEPart) -> str:
    try:
        content: Any = part.get_content()
    except LookupError, ValueError, AssertionError, KeyError:  # unknown charset, bad encoding
        raw = part.get_payload(decode=True)
        content = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else ""
    content = content if isinstance(content, str) else ""
    if part.get_content_subtype() == "html":
        content = html_to_text(content)
    return clean_text(content).strip()


def _is_attachment(part: EmailMessage) -> bool:
    return part.is_attachment() or part.get_filename() is not None


def _collect_attachment(
    part: EmailMessage, parsed: ParsedEmail, budget: _Budget, work_dir: Path
) -> None:
    payload = part.get_payload(decode=True)
    data = payload if isinstance(payload, bytes) else b""
    budget.count_bytes(len(data))
    position = len(parsed.attachments) + 1
    try:
        supported = bool(data) and detect_kind(data[:HEAD_BYTES]) is FileKind.PDF
    except UnsupportedFileTypeError:
        supported = False
    attachment = Attachment(
        position=position,
        filename=sanitize_filename(_filename(part)),
        content_type=part.get_content_type()[:127],
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        supported=supported,
    )
    if supported:
        target = work_dir / f"attachment-{position}.pdf"
        target.write_bytes(data)
        attachment.path = target.name
    parsed.attachments.append(attachment)


def _filename(part: EmailMessage) -> str | None:
    try:
        return part.get_filename()
    except ValueError, TypeError, IndexError:
        return None
