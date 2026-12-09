"""Restricted subprocess that reads an untrusted PDF: native text per page, OCR where missing.

Run as ``python -I -m digarta.processing.sandbox <request.json>``. Resource limits are applied
before any PDF byte is parsed. The result is written as JSON into the work directory; the
worker validates it before using anything from it. Nothing here touches the database.
"""

import json
import resource
import sys
from pathlib import Path
from typing import Any, Final

MIN_NATIVE_CHARS: Final = 20  # non-whitespace characters for a page to count as native text
RESULT_FILE: Final = "result.json"
OCR_FILE: Final = "ocr.pdf"
BODY_FILE: Final = "body.pdf"


class SandboxError(Exception):
    """A permanent problem with the input; the code is reported to the worker."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def apply_limits(limits: dict[str, int]) -> None:
    """Hard limits for this process and every child it starts (Tesseract)."""
    for name, value in (
        ("RLIMIT_AS", limits["memory_bytes"]),
        ("RLIMIT_CPU", limits["cpu_seconds"]),
        ("RLIMIT_FSIZE", limits["file_bytes"]),
        ("RLIMIT_NPROC", limits["max_processes"]),
        ("RLIMIT_CORE", 0),
    ):
        kind = getattr(resource, name)
        _, hard = resource.getrlimit(kind)
        # Limits can only be tightened: never above an existing hard limit.
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)
        resource.setrlimit(kind, (value, value))


def _visible_chars(text: str) -> int:
    return sum(1 for char in text if not char.isspace())


def extract(
    input_path: Path, work_dir: Path, *, languages: str, max_pages: int, ocr: bool = True
) -> dict[str, Any]:
    """Return ``{"pages": [...], "ocr_pdf": bool, "versions": {...}}`` or raise SandboxError.

    With ``ocr=False`` every page counts as native text (used for generated PDFs).
    """
    # Imported here, after ``apply_limits``: parsing libraries never run without limits.
    import pypdf
    from pypdf.errors import FileNotDecryptedError, LimitReachedError, PyPdfError

    try:
        reader = pypdf.PdfReader(input_path, strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise SandboxError("pdf_encrypted")
        page_count = len(reader.pages)
        if page_count > max_pages:
            raise SandboxError("too_many_pages")
        if page_count == 0:
            raise SandboxError("pdf_invalid")
        native = [page.extract_text() or "" for page in reader.pages]
    except FileNotDecryptedError:
        raise SandboxError("pdf_encrypted") from None
    except LimitReachedError:  # pypdf's own decompression limits (for example 75 MB per stream)
        raise SandboxError("processing_resource_limit") from None
    except PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError:
        raise SandboxError("pdf_invalid") from None

    ocr_pages = [
        i + 1 for i, text in enumerate(native) if ocr and _visible_chars(text) < MIN_NATIVE_CHARS
    ]
    pages = [
        {"page": i + 1, "source": "native", "text": text}
        for i, text in enumerate(native)
        if i + 1 not in ocr_pages
    ]
    versions = {"pypdf": pypdf.__version__}
    if ocr_pages:
        recognised, ocr_versions = _ocr(input_path, work_dir / OCR_FILE, ocr_pages, languages)
        versions |= ocr_versions
        pages += [
            {"page": number, "source": "ocr", "text": recognised[number - 1]}
            for number in ocr_pages
        ]
    pages.sort(key=lambda item: int(str(item["page"])))
    return {"pages": pages, "ocr_pdf": bool(ocr_pages), "versions": versions}


def _ocr(
    input_path: Path, output_path: Path, pages: list[int], languages: str
) -> tuple[list[str], dict[str, str]]:
    import ocrmypdf  # heavy; only loaded when a page needs OCR
    import pypdf
    from ocrmypdf import exceptions

    try:
        ocrmypdf.ocr(
            input_path,
            output_path,
            language=languages.split("+"),
            pages=",".join(str(page) for page in pages),
            force_ocr=True,  # selected pages only; they have (almost) no text layer
            jobs=1,
            output_type="pdf",  # no PDF/A conversion, no Ghostscript (ADR-0006)
            optimize=0,
            rasterizer="pypdfium",
            progress_bar=False,
        )
    except exceptions.EncryptedPdfError:
        raise SandboxError("pdf_encrypted") from None
    except exceptions.InputFileError, exceptions.UnsupportedImageFormatError:
        raise SandboxError("pdf_invalid") from None
    reader = pypdf.PdfReader(output_path)
    texts = [page.extract_text() or "" for page in reader.pages]
    return texts, {"ocrmypdf": ocrmypdf.__version__, "tesseract": _tesseract_version()}


def _tesseract_version() -> str:
    from ocrmypdf._exec import tesseract

    return str(tesseract.version())


def extract_email(
    input_path: Path,
    work_dir: Path,
    *,
    max_pages: int,
    max_attachment_bytes: int,
    font_path: str,
) -> dict[str, Any]:
    """Mail body as a PDF with its text, plus the attachment list (ADR-0010)."""
    from digarta.processing.body_pdf import render_body_pdf
    from digarta.processing.email import EmailError, parse_email

    try:
        parsed = parse_email(
            input_path,
            work_dir,
            max_attachment_bytes=max_attachment_bytes,
            max_total_bytes=4 * max_attachment_bytes,
        )
    except EmailError as exc:
        raise SandboxError(exc.code) from None
    body_pdf = work_dir / BODY_FILE
    render_body_pdf(body_pdf, parsed.headers, parsed.body, font_path=Path(font_path))
    result = extract(body_pdf, work_dir, languages="", max_pages=max_pages, ocr=False)
    result["body_pdf"] = True
    result["attachments"] = [vars(attachment) for attachment in parsed.attachments]
    return result


def main(argv: list[str]) -> int:
    request = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    apply_limits(request["limits"])
    work_dir = Path(request["work_dir"])
    try:
        if request.get("mode") == "render":
            result: dict[str, Any] = render(
                Path(request["input"]),
                work_dir,
                [int(page) for page in request["pages"]],
                dpi=int(request["dpi"]),
                max_side=int(request["max_side"]),
            )
        elif request.get("mode") == "eml":
            result = extract_email(
                Path(request["input"]),
                work_dir,
                max_pages=request["max_pages"],
                max_attachment_bytes=request["max_attachment_bytes"],
                font_path=request["font_path"],
            )
        else:
            result = extract(
                Path(request["input"]),
                work_dir,
                languages=request["languages"],
                max_pages=request["max_pages"],
            )
    except SandboxError as exc:
        result = {"error": exc.code}
    except MemoryError:
        result = {"error": "processing_resource_limit"}
    (work_dir / RESULT_FILE).write_text(json.dumps(result), encoding="utf-8")
    return 0


def render(
    input_path: Path, work_dir: Path, pages: list[int], *, dpi: int, max_side: int
) -> dict[str, Any]:
    """Page images for an OCR model (0.8.0, ADR-0023): ``page-<n>.png`` per requested page,
    at ``dpi`` and at most ``max_side`` pixels on the longer side. The PDF is not changed."""
    import pypdfium2 as pdfium  # type: ignore[import-untyped]  # after the limits, like every parser

    try:
        pdf = pdfium.PdfDocument(input_path)
    except pdfium.PdfiumError as exc:
        code = "pdf_encrypted" if "password" in str(exc).lower() else "pdf_invalid"
        raise SandboxError(code) from None
    rendered = []
    for number in pages:
        if not 1 <= number <= len(pdf):
            continue
        image = pdf[number - 1].render(scale=dpi / 72).to_pil().convert("RGB")
        if max(image.size) > max_side:
            image.thumbnail((max_side, max_side))
        image.save(work_dir / f"page-{number}.png", "PNG", optimize=True)
        rendered.append(number)
    pdf.close()
    return {"rendered": rendered}


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
