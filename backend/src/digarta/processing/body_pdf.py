"""Render the mail body as a plain-text PDF (ADR-0010). Runs inside the sandbox."""

from pathlib import Path
from typing import Final

LABELS: Final = {"From": "From", "To": "To", "Cc": "Cc", "Date": "Date", "Subject": "Subject"}
FONT_SIZE: Final = 10


def render_body_pdf(
    target: Path, headers: dict[str, str], body: str, *, font_path: Path | None
) -> None:
    """Header block, a rule, then the body text. Unicode needs a TrueType font (DejaVu Sans);
    without it, characters outside Latin-1 are replaced so the PDF can still be produced."""
    from fpdf import FPDF

    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_creator("DIGARTA")
    if font_path is not None and font_path.is_file():
        pdf.add_font("Body", "", str(font_path))
        family = "Body"

        def fit(text: str) -> str:
            return text

    else:
        family = "Helvetica"

        def fit(text: str) -> str:
            return text.encode("latin-1", "replace").decode("latin-1")

    pdf.add_page()
    pdf.set_font(family, size=FONT_SIZE)
    width = pdf.epw
    for name, label in LABELS.items():
        if name in headers:
            pdf.multi_cell(
                width, 5, fit(f"{label}: {headers[name]}"), new_x="LMARGIN", new_y="NEXT"
            )
    pdf.ln(2)
    pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + width, pdf.get_y())
    pdf.ln(4)
    pdf.multi_cell(width, 5, fit(body or " "), new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(target))
