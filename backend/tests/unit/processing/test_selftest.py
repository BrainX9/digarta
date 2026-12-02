"""The OCR self-test: PDF generation and result checks (real OCR runs in the image check)."""

from pathlib import Path
from typing import Any

import pytest
from pypdf import PdfReader

from digarta import cli
from digarta.core.config import Settings
from digarta.processing import selftest
from digarta.processing.models import TextSource
from digarta.processing.runner import ExtractedAttachment, ExtractedPage, Extraction
from digarta.storage.layout import FileKind


def test_mixed_pdf_has_a_text_page_and_an_image_page(tmp_path: Path) -> None:
    path = tmp_path / "mixed.pdf"
    selftest.build_mixed_pdf(path)
    reader = PdfReader(path)
    assert len(reader.pages) == 2
    assert selftest.NATIVE_TEXT in (reader.pages[0].extract_text() or "")
    assert not (reader.pages[1].extract_text() or "").strip()  # image only: needs OCR


EMAIL_OK = (
    [ExtractedPage(1, TextSource.NATIVE, f"From: x\n{selftest.EMAIL_TEXT}\n")],
    (ExtractedAttachment(1, "a.pdf", "application/pdf", 10, "0" * 64, True, None),),
)


def _fake(
    monkeypatch: pytest.MonkeyPatch,
    pages: list[ExtractedPage],
    ocr: bool,
    email: tuple[list[ExtractedPage], tuple[ExtractedAttachment, ...]] = EMAIL_OK,
) -> None:
    async def fake_extract(
        _source: Path, work_dir: Path, _settings: Any, kind: FileKind = FileKind.PDF
    ) -> Extraction:
        if kind is FileKind.EML:
            return Extraction(
                pages=email[0], ocr_pdf=None, version="0" * 16, languages="", attachments=email[1]
            )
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


@pytest.mark.parametrize(
    ("email", "problem"),
    [
        (([ExtractedPage(1, TextSource.NATIVE, "Gr??e ? 12,50 ?")], EMAIL_OK[1]), "Unicode"),
        ((EMAIL_OK[0], ()), "attachment"),
    ],
)
def test_selftest_email_checks(
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    capsys: pytest.CaptureFixture[str],
    email: tuple[list[ExtractedPage], tuple[ExtractedAttachment, ...]],
    problem: str,
) -> None:
    _fake(monkeypatch, GOOD, True, email)
    assert selftest.main(settings) == 1
    assert problem in capsys.readouterr().out


def test_selftest_email_is_valid(tmp_path: Path) -> None:
    from email import message_from_bytes
    from email.policy import default

    path = tmp_path / "mail.eml"
    selftest.build_email(path)
    parsed = message_from_bytes(path.read_bytes(), policy=default)
    assert selftest.EMAIL_TEXT in parsed.get_body().get_content()  # type: ignore[union-attr]
    assert [part.get_filename() for part in parsed.iter_attachments()] == ["a.pdf"]
