"""Generic file names and when the AI title replaces the current one (0.8.0)."""

import pytest

from digarta.documents.titles import generic_name, keep_title


@pytest.mark.parametrize(
    "name",
    [
        "scan.pdf",
        "scan_001.pdf",
        "document.pdf",
        "Dokument (2).pdf",
        "IMG_1234.pdf",
        "IMG_20261208_142233.pdf",
        "DSC00042.pdf",
        "PXL_20261208_101010.pdf",
        "20261208_001.pdf",
        "2026-12-08.pdf",
        "Scanned Document 8 Dec 2026 at 14.28.pdf",
        "Gescanntes Dokument 3.pdf",
        "ScanPush 2026-12-08 14-28.pdf",
        "a1b2c3d4e5f6a7b8.pdf",
        "untitled.pdf",
        "",
        None,
    ],
)
def test_generic_names(name: str | None) -> None:
    assert generic_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "Rechnung März.pdf",
        "Unfallbericht_Klasse4_mit_Stichpunkten.pdf",
        "Scan Rechnung Telekom.pdf",
        "Kopie (2) Vertrag.pdf",
        "Stromrechnung November 2026.pdf",
    ],
)
def test_meaningful_names(name: str) -> None:
    assert not generic_name(name)


def test_which_titles_stay() -> None:
    # The user's, the chat's and Paperless-ngx's titles always stay.
    for origin in ("manual", "chat", "paperless"):
        assert keep_title("Mein Titel", origin, "scan.pdf", "scan")
    # A starting title from a meaningful file name stays; from a generic one it is replaced.
    assert keep_title("Vertrag Miete", "filename", "Vertrag Miete.pdf", "Vertrag Miete")
    assert keep_title("Vertrag Miete", None, "Vertrag Miete.pdf", "Vertrag Miete")
    assert not keep_title("scan_001", "filename", "scan_001.pdf", "scan_001")
    # Titles from the AI, rules or automations are replaced by a new AI title.
    for origin in ("ai", "rule", "automation"):
        assert not keep_title("Alter KI-Titel", origin, "Vertrag Miete.pdf", "Vertrag Miete")
