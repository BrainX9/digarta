"""``digarta ocr-selftest``: real OCR and e-mail rendering on synthetic files, in the image (CI)."""

import asyncio
import io
import tempfile
from pathlib import Path
from typing import Final

from digarta.core.config import Settings
from digarta.processing.models import TextSource
from digarta.processing.runner import extract_text
from digarta.storage.layout import FileKind

NATIVE_TEXT: Final = "Synthetic native page with a text layer for DIGARTA."
# ASCII only: Pillow's bundled font has no umlaut glyphs. OCRmyPDF still fails without the
# German model, because the self-test uses the configured languages (deu+eng).
SCANNED_TEXT: Final = "Rechnung Nummer 2026"
# Needs the DejaVu font in the image: without it these characters become "?".
EMAIL_TEXT: Final = "Größe ß 12,50 € Müller"


def build_mixed_pdf(path: Path) -> None:
    """Page 1 has a text layer; page 2 is an image only (a "scan")."""
    from fpdf import FPDF
    from PIL import Image, ImageDraw, ImageFont
    from pypdf import PdfWriter

    native = FPDF()
    native.add_page()
    native.set_font("Helvetica", size=14)
    native.multi_cell(0, 10, NATIVE_TEXT)

    scan = Image.new("L", (2480, 3508), 255)  # A4 at 300 dpi
    ImageDraw.Draw(scan).text(
        (200, 400), SCANNED_TEXT, fill=0, font=ImageFont.load_default(size=120)
    )
    scanned = io.BytesIO()
    scan.save(scanned, "PDF", resolution=300)

    writer = PdfWriter()
    writer.append(io.BytesIO(bytes(native.output())))
    writer.append(io.BytesIO(scanned.getvalue()))
    with path.open("wb") as handle:
        writer.write(handle)


def build_email(path: Path) -> None:
    """A mail with umlauts and the euro sign in the body, plus one PDF attachment."""
    from email.message import EmailMessage
    from email.policy import default

    from fpdf import FPDF

    attachment = FPDF()
    attachment.add_page()
    attachment.set_font("Helvetica", size=12)
    attachment.multi_cell(0, 8, NATIVE_TEXT)
    message = EmailMessage(policy=default)
    message["From"] = "Self Test <selftest@example.org>"
    message["Subject"] = "DIGARTA self-test"
    message.set_content(EMAIL_TEXT)
    message.add_attachment(
        bytes(attachment.output()), maintype="application", subtype="pdf", filename="a.pdf"
    )
    path.write_bytes(message.as_bytes(policy=default))


async def _email_problems(settings: Settings, tmp: Path) -> list[str]:
    source = tmp / "mail.eml"
    build_email(source)
    work_dir = tmp / "email-work"
    work_dir.mkdir(mode=0o700)
    extraction = await extract_text(source, work_dir, settings, kind=FileKind.EML)
    problems = []
    body = " ".join(" ".join(page.text for page in extraction.pages).split())
    if EMAIL_TEXT not in body:
        problems.append(f"e-mail body text not rendered with Unicode: {body[:120]!r}")
    if [a.supported for a in extraction.attachments] != [True]:
        problems.append("PDF attachment of the e-mail not recognised")
    return problems


async def run_selftest(settings: Settings) -> list[str]:
    """Return a list of problems (empty when OCR and e-mail processing work as expected)."""
    with tempfile.TemporaryDirectory() as tmp:
        email_problems = await _email_problems(settings, Path(tmp))
        source = Path(tmp) / "mixed.pdf"
        build_mixed_pdf(source)
        work_dir = Path(tmp) / "work"
        work_dir.mkdir(mode=0o700)
        extraction = await extract_text(source, work_dir, settings)
    problems = []
    sources = [(page.page, page.source) for page in extraction.pages]
    if sources != [(1, TextSource.NATIVE), (2, TextSource.OCR)]:
        problems.append(f"unexpected page sources: {sources}")
    else:
        if NATIVE_TEXT not in extraction.pages[0].text:
            problems.append("native text missing on page 1")
        recognised = " ".join(extraction.pages[1].text.split())
        if SCANNED_TEXT not in recognised:
            problems.append(f"OCR text on page 2 not recognised: {recognised[:80]!r}")
    if extraction.ocr_pdf is None:
        problems.append("no OCR PDF produced")
    return problems + email_problems


def main(settings: Settings) -> int:
    problems = asyncio.run(run_selftest(settings))
    for problem in problems:
        print(f"error: {problem}")
    if not problems:
        print("Self-test passed: native and OCR text on the right pages, e-mail body with Unicode")
    return 1 if problems else 0
