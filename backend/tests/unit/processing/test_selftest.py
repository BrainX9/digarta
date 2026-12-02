"""The OCR self-test: PDF generation and result checks (real OCR runs in the image check)."""

from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from digarta import cli
from digarta.core.config import Settings
from digarta.processing import selftest
from digarta.processing.models import TextSource
from digarta.processing.runner import ExtractedPage, Extraction


def test_mixed_pdf_has_a_text_page_and_an_image_page(tmp_path: Path) -> None:
    path = tmp_path / "mixed.pdf"
    selftest.build_mixed_pdf(path)
    reader = PdfReader(path)
    assert len(reader.pages) == 2
    assert selftest.NATIVE_TEXT in (reader.pages[0].extract_text() or "")
    assert not (reader.pages[1].extract_text() or "").strip()  # image only: needs OCR


def _fake(monkeypatch: pytest.MonkeyPatch, pages: list[ExtractedPage], ocr: bool) -> None:
    async def fake_extract(_source: Path, work_dir: Path, _settings: Any) -> Extraction:
        return Extraction(
            pages=pages,
            ocr_pdf=work_dir / "ocr.pdf" if ocr else None,
            version="0" * 16,
            languages="deu+eng",
        )

    monkeypatch.setattr(selftest, "extract_text", fake_extract)


GOOD = [
    ExtractedPage(1, TextSource.NATIVE, selftest.NATIVE_TEXT),
    ExtractedPage(2, TextSource.OCR, "Rechnung\nNummer   2026\n"),
]


@pytest.mark.parametrize(
    ("pages", "ocr", "problem"),
    [
        (GOOD, True, None),
        (GOOD, False, "no OCR PDF"),
        ([GOOD[0]], True, "unexpected page sources"),
        ([ExtractedPage(1, TextSource.NATIVE, "x"), GOOD[1]], True, "native text missing"),
        ([GOOD[0], ExtractedPage(2, TextSource.OCR, "Rechnunq")], True, "not recognised"),
    ],
)
def test_selftest_checks(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    pages: list[ExtractedPage],
    ocr: bool,
    problem: str | None,
) -> None:
    _fake(monkeypatch, pages, ocr)
    exit_code = selftest.main(settings)
    out = capsys.readouterr().out
    if problem is None:
        assert exit_code == 0
        assert "passed" in out
    else:
        assert exit_code == 1
        assert problem in out


def test_cli_command(monkeypatch: pytest.MonkeyPatch, settings: Settings) -> None:
    _fake(monkeypatch, GOOD, True)
    assert cli.main(["ocr-selftest"]) == 0
