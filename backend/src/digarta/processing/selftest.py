"""``digarta ocr-selftest``: real OCR on a synthetic mixed PDF, run in the built image (CI)."""

import asyncio
import io
import tempfile
from pathlib import Path
from typing import Final

from digarta.core.config import Settings
from digarta.processing.models import TextSource
from digarta.processing.runner import extract_text

NATIVE_TEXT: Final = "Synthetic native page with a text layer for DIGARTA."
# ASCII only: Pillow's bundled font has no umlaut glyphs. OCRmyPDF still fails without the
# German model, because the self-test uses the configured languages (deu+eng).
SCANNED_TEXT: Final = "Rechnung Nummer 2026"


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


async def run_selftest(settings: Settings) -> list[str]:
    """Return a list of problems (empty when OCR works as expected)."""
    with tempfile.TemporaryDirectory() as tmp:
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
    return problems


def main(settings: Settings) -> int:
    problems = asyncio.run(run_selftest(settings))
    for problem in problems:
        print(f"error: {problem}")
    if not problems:
        print("OCR self-test passed: native text and OCR text recognised on the right pages")
    return 1 if problems else 0
