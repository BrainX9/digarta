"""Synthetic e-mails for tests (no real messages)."""

from email.message import EmailMessage
from email.policy import default

from tests.pdfs import text_pdf

HTML = (
    "<html><head><title>T</title><style>p{color:red}</style>"
    "<script>alert('x')</script></head><body>"
    '<p onclick="steal()">Rechnung über <b>12,50 €</b></p>'
    '<img src="https://tracker.example.org/pixel.png">'
    "<div>Zeile&nbsp;zwei<br>Zeile drei</div></body></html>"
)


def message(
    *,
    subject: str = "Synthetic invoice Größe",
    text: str | None = "Hallo,\nanbei die Rechnung über 12,50 €.\n",
    html: str | None = None,
) -> EmailMessage:
    msg = EmailMessage(policy=default)
    msg["From"] = "Alice Example <alice@example.org>"
    msg["To"] = "bob@example.org"
    msg["Date"] = "Wed, 02 Dec 2026 09:00:00 +0100"
    msg["Subject"] = subject
    if text is not None:
        msg.set_content(text)
    if html is not None:
        if text is None:
            msg.set_content(html, subtype="html")
        else:
            msg.add_alternative(html, subtype="html")
    return msg


def with_pdf(msg: EmailMessage, name: str = "rechnung.pdf", body: str = "Invoice") -> EmailMessage:
    msg.add_attachment(
        text_pdf(f"{body} synthetic attachment page with enough text."),
        maintype="application",
        subtype="pdf",
        filename=name,
    )
    return msg


def forwarded(inner: EmailMessage) -> EmailMessage:
    outer = message(subject="Fwd: forwarded", text="Siehe weitergeleitete Nachricht.\n")
    outer.add_attachment(inner)
    return outer


def as_bytes(msg: EmailMessage) -> bytes:
    return msg.as_bytes(policy=default)
