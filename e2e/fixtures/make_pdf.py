"""Writes the synthetic invoice used by the end-to-end test (run from backend/ with uv).

cd backend && uv run python ../e2e/fixtures/make_pdf.py
"""

from datetime import UTC, datetime
from pathlib import Path

from fpdf import FPDF

LINES = [
    "Musterbank AG",
    "Bahnhofstrasse 1, 12345 Musterstadt",
    "",
    "RECHNUNG Nr. 4711",
    "Rechnungsdatum: 30.11.2026",
    "",
    "Kontofuehrungsgebuehr November 2026",
    "Gesamtbetrag: 12,50 EUR",
]

pdf = FPDF()
pdf.set_creation_date(datetime(2026, 12, 1, tzinfo=UTC))  # reproducible bytes
pdf.add_page()
pdf.set_font("Helvetica", size=12)
for line in LINES:
    pdf.cell(0, 8, line, new_x="LMARGIN", new_y="NEXT")
(Path(__file__).parent / "rechnung-musterbank.pdf").write_bytes(bytes(pdf.output()))
