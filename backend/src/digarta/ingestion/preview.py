"""Which stored file is shown in the preview (#23). Never the raw e-mail."""

from pathlib import Path
from typing import Final

from digarta.ingestion.models import Document
from digarta.storage.layout import FileKind, StorageLayout

# Served only for the PDF.js preview: a browser opening the URL directly downloads the file
# instead of rendering it (and running its own PDF JavaScript); a sandbox CSP blocks the rest.
PREVIEW_HEADERS: Final = {
    "Content-Disposition": 'attachment; filename="preview.pdf"',
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
}


def preview_path(layout: StorageLayout, document: Document) -> Path | None:
    """PDFs: the OCR version if there is one, else the original. E-mails: the body PDF."""
    if document.kind == FileKind.EML:
        candidates = [layout.derived_path(document.id, "body.pdf")]
    else:
        candidates = [
            layout.derived_path(document.id, "ocr.pdf"),
            layout.original_path(document.id, FileKind.PDF),
        ]
    return next((path for path in candidates if path.is_file()), None)
