"""E-mail parsing in the sandbox: structure limits, HTML to text, headers, attachments (#22)."""

from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import pypdf
import pytest

from digarta.processing import email as email_module
from digarta.processing.body_pdf import render_body_pdf
from digarta.processing.email import EmailError, clean_text, html_to_text, parse_email
from tests.emails import HTML, as_bytes, forwarded, message, with_pdf
from tests.pdfs import text_pdf

MB = 1024 * 1024
DEJAVU = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")


@pytest.fixture
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def parse(tmp_path: Path, work: Path, data: bytes, **limits: int) -> email_module.ParsedEmail:
    source = tmp_path / "in.eml"
    source.write_bytes(data)
    options = {"max_attachment_bytes": 10 * MB, "max_total_bytes": 40 * MB} | limits
    return parse_email(source, work, **options)


def test_plain_text_body_and_headers(tmp_path: Path, work: Path) -> None:
    parsed = parse(tmp_path, work, as_bytes(message()))
    assert parsed.headers == {
        "From": "Alice Example <alice@example.org>",
        "To": "bob@example.org",
        "Date": "Wed, 02 Dec 2026 09:00:00 +0100",
        "Subject": "Synthetic invoice Größe",
    }
    assert parsed.body == "Hallo,\nanbei die Rechnung über 12,50 €."
    assert parsed.attachments == []


def test_plain_text_wins_over_html(tmp_path: Path, work: Path) -> None:
    parsed = parse(tmp_path, work, as_bytes(message(html=HTML)))
    assert "anbei die Rechnung" in parsed.body
    assert "Zeile" not in parsed.body


def test_html_only_is_reduced_to_text(tmp_path: Path, work: Path) -> None:
    parsed = parse(tmp_path, work, as_bytes(message(text=None, html=HTML)))
    assert parsed.body == "Rechnung über 12,50 €\n\nZeile zwei\nZeile drei"
    for unsafe in ("alert", "steal", "onclick", "tracker", "color:red", "<", "T\n"):
        assert unsafe not in parsed.body


@pytest.mark.parametrize(
    ("html", "text"),
    [
        ("<p>a</p><p>b</p>", "a\n\nb"),
        ("<script>x</script><SCRIPT>y</SCRIPT>visible", "visible"),
        ("<style>a{}</style><noscript>n</noscript>&lt;b&gt; &amp; &euro;", "<b> & €"),
        ("<head><title>t</title></head>   many    spaces  ", "many spaces"),
        ("</style>unbalanced end tag", "unbalanced end tag"),
        ('<a href="javascript:x()">link text</a>', "link text"),
    ],
)
def test_html_to_text(html: str, text: str) -> None:
    assert html_to_text(html) == text


def test_clean_text_keeps_line_breaks_only() -> None:
    assert clean_text("a\u0000b‮c\td\ne\r") == "abc\td\ne"


def test_encoded_and_hostile_headers(tmp_path: Path, work: Path) -> None:
    raw = (
        b"From: =?utf-8?q?J=C3=BCrgen_M=C3=BCller?= <j@example.org>\r\n"
        b"Subject: =?utf-8?b?R3LDtsOfZQ==?= " + b"x" * 600 + b"\r\n"
        b"Date: Wed, 02 Dec 2026 09:00:00 +0100\r\n"
        b"To: =?broken?q?=FF?= <b@example.org>\r\n\r\nbody\r\n"
    )
    parsed = parse(tmp_path, work, raw)
    assert parsed.headers["From"] == "Jürgen Müller <j@example.org>"
    assert parsed.headers["Subject"].startswith("Größe x")
    assert len(parsed.headers["Subject"]) == email_module.MAX_HEADER_LENGTH
    assert "b@example.org" in parsed.headers["To"]


def test_pdf_and_other_attachments(tmp_path: Path, work: Path) -> None:
    msg = with_pdf(message(), "../../etc/rechnung.pdf")
    msg.add_attachment(b"\x89PNG\r\n\x1a\n" + b"0" * 50, maintype="image", subtype="png")
    msg.add_attachment(
        text_pdf("Disguised synthetic PDF with enough text."),
        maintype="text",
        subtype="plain",
        filename="notes.txt",
    )
    msg.add_attachment(
        b"<html>not a pdf</html>", maintype="application", subtype="pdf", filename="fake.pdf"
    )
    parsed = parse(tmp_path, work, as_bytes(msg))
    summary = [(a.position, a.filename, a.content_type, a.supported) for a in parsed.attachments]
    assert summary == [
        (1, "rechnung.pdf", "application/pdf", True),
        (2, None, "image/png", False),
        (3, "notes.txt", "text/plain", True),  # detected by content, not by the claimed type
        (4, "fake.pdf", "application/pdf", False),
    ]
    assert sorted(p.name for p in work.iterdir()) == ["attachment-1.pdf", "attachment-3.pdf"]
    assert (work / "attachment-1.pdf").read_bytes().startswith(b"%PDF")
    first = parsed.attachments[0]
    assert first.path == "attachment-1.pdf"
    assert len(first.sha256) == 64


def test_forwarded_message_body_and_attachments(tmp_path: Path, work: Path) -> None:
    inner = with_pdf(message(subject="Inner", text="Innere Nachricht\nzweite Zeile"), "inner.pdf")
    parsed = parse(tmp_path, work, as_bytes(forwarded(inner)))
    assert parsed.body.startswith("Siehe weitergeleitete Nachricht.")
    assert "---------- Forwarded message ----------" in parsed.body
    assert "Subject: Inner" in parsed.body
    assert "> Innere Nachricht\n> zweite Zeile" in parsed.body
    assert [(a.filename, a.supported) for a in parsed.attachments] == [("inner.pdf", True)]


def test_empty_forwarded_part_is_ignored(tmp_path: Path, work: Path) -> None:
    raw = (
        b"From: a@example.org\r\nSubject: s\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/plain\r\n\r\nouter\r\n"
        b"--b\r\nContent-Type: message/rfc822\r\n\r\n"
        b"--b--\r\n"
    )
    parsed = parse(tmp_path, work, raw)
    assert parsed.body.startswith("outer")


def test_broken_encodings_are_tolerated(tmp_path: Path, work: Path) -> None:
    raw = (
        b"From: a@example.org\r\nSubject: s\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/plain; charset=x-unknown-charset\r\n\r\nk\xe4se\r\n"
        b"--b\r\nContent-Type: application/pdf\r\nContent-Transfer-Encoding: base64\r\n"
        b'Content-Disposition: attachment; filename="broken.pdf"\r\n\r\n!!!not base64!!!\r\n'
        b"--b--\r\n"
    )
    parsed = parse(tmp_path, work, raw)
    assert parsed.body.startswith("k")
    assert [(a.filename, a.supported) for a in parsed.attachments] == [("broken.pdf", False)]


def _nested(depth: int) -> bytes:
    msg = message()
    for _ in range(depth):
        outer = EmailMessage(policy=default)
        outer["From"] = "a@example.org"
        outer["Subject"] = "nested"
        outer.make_mixed()
        outer.attach(msg)
        msg = outer
    return as_bytes(msg)


def test_limits(tmp_path: Path, work: Path) -> None:
    many = message()
    for i in range(email_module.MAX_PARTS + 1):
        many.add_attachment(b"x", maintype="text", subtype="plain", filename=f"{i}.txt")
    with pytest.raises(EmailError, match="email_too_complex"):
        parse(tmp_path, work, as_bytes(many))
    with pytest.raises(EmailError, match="email_too_complex"):
        parse(tmp_path, work, _nested(email_module.MAX_DEPTH + 2))
    big = with_pdf(message())
    with pytest.raises(EmailError, match="email_too_complex"):
        parse(tmp_path, work, as_bytes(big), max_attachment_bytes=100)
    two = with_pdf(with_pdf(message(), "a.pdf", "One"), "b.pdf", "Two")
    with pytest.raises(EmailError, match="email_too_complex"):
        parse(tmp_path, work, as_bytes(two), max_attachment_bytes=10 * MB, max_total_bytes=1500)


def test_nested_forwarding_depth(tmp_path: Path, work: Path) -> None:
    msg = message(text="innermost")
    for _ in range(email_module.MAX_DEPTH + 1):
        msg = forwarded(msg)
    with pytest.raises(EmailError, match="email_too_complex"):
        parse(tmp_path, work, as_bytes(msg))


@pytest.mark.parametrize("data", [b"", b"\x00\x01\x02 no headers at all"])
def test_unreadable_messages(tmp_path: Path, work: Path, data: bytes) -> None:
    with pytest.raises(EmailError, match="email_invalid"):
        parse(tmp_path, work, data)


def test_parser_errors_count_as_invalid(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        raise ValueError("synthetic")

    monkeypatch.setattr(BytesParser, "parse", broken)
    with pytest.raises(EmailError, match="email_invalid"):
        parse(tmp_path, work, as_bytes(message()))


def test_unreadable_attachment_names(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> str:
        raise ValueError("synthetic")

    monkeypatch.setattr(EmailMessage, "get_filename", broken)
    msg = with_pdf(message())
    msg.add_attachment(b"x", maintype="text", subtype="plain", disposition="attachment")
    parsed = parse(tmp_path, work, as_bytes(msg))
    assert [a.filename for a in parsed.attachments] == [None, None]


@pytest.mark.parametrize("font", [DEJAVU, None, Path("/nonexistent.ttf")])
def test_body_pdf(tmp_path: Path, font: Path | None) -> None:
    target = tmp_path / "body.pdf"
    headers = {"From": "Jürgen <j@example.org>", "Subject": "Größe ß €"}
    body = "Rechnung über 12,50 €\n" + "Lange-Zeile-ohne-Leerzeichen" * 20 + "\n" + "Zeile\n" * 90
    render_body_pdf(target, headers, body, font_path=font)
    reader = pypdf.PdfReader(target)
    assert len(reader.pages) >= 2
    first = reader.pages[0].extract_text() or ""
    assert "From: J" in first
    if font is DEJAVU and DEJAVU.is_file():
        assert "Größe ß €" in first
    else:
        assert "Größe ß ?" in first  # Latin-1 fallback without a Unicode font


def test_empty_body_still_renders(tmp_path: Path) -> None:
    target = tmp_path / "body.pdf"
    render_body_pdf(target, {}, "", font_path=None)
    assert len(pypdf.PdfReader(target).pages) == 1


def test_blank_lines_are_collapsed() -> None:
    assert html_to_text("<p>a</p><br><br><br><p>b</p>") == "a\n\nb"


def test_undecodable_header_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    msg = message()

    def broken(*_: object, **__: object) -> None:
        raise ValueError("synthetic")

    monkeypatch.setattr(type(msg), "get", broken)
    assert email_module._header(msg, "Subject") == ""


def _rfc822_chain(depth: int) -> bytes:
    """Messages directly inside messages, without multipart levels in between."""
    data = b"From: a@example.org\r\nSubject: innermost\r\n\r\ntext\r\n"
    for _ in range(depth):
        data = (
            b"From: a@example.org\r\nSubject: wrapper\r\nMIME-Version: 1.0\r\n"
            b"Content-Type: message/rfc822\r\n\r\n" + data
        )
    return data


def test_direct_message_nesting(tmp_path: Path, work: Path) -> None:
    parsed = parse(tmp_path, work, _rfc822_chain(3))
    assert "Subject: innermost" in parsed.body
    with pytest.raises(EmailError, match="email_too_complex"):
        parse(tmp_path, work, _rfc822_chain(email_module.MAX_DEPTH + 2))


def test_forwarded_part_without_message_is_skipped(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(email_module, "_inner_message", lambda part: None)
    parsed = parse(tmp_path, work, as_bytes(forwarded(message(text="hidden"))))
    assert "hidden" not in parsed.body
    assert "Forwarded" not in parsed.body
