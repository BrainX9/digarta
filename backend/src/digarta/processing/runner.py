"""Start the extraction sandbox with limits and a hard timeout; validate what comes back.

The subprocess output is untrusted: it is size-limited, schema-validated and cleaned before
anything reaches the database.
"""

import asyncio
import contextlib
import hashlib
import json
import os
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final, Literal

import structlog
from pydantic import BaseModel, Field, ValidationError

from digarta.core.config import Settings
from digarta.processing.models import TextSource
from digarta.processing.sandbox import BODY_FILE, MIN_NATIVE_CHARS, OCR_FILE, RESULT_FILE
from digarta.storage.layout import FileKind

log = structlog.get_logger(__name__)

# ``-I``: isolated mode, no environment variables or user site-packages influence Python.
SANDBOX_COMMAND: Final = (sys.executable, "-I", "-m", "digarta.processing.sandbox")
MAX_RESULT_BYTES: Final = 64 * 1024 * 1024
MAX_PAGE_TEXT: Final = 1_000_000
MAX_STDERR_LOG: Final = 2000
# Signals that mean "a resource limit was hit": SIGKILL (memory/OOM), SIGXCPU and SIGXFSZ.
_LIMIT_SIGNALS: Final = frozenset({signal.SIGKILL, signal.SIGXCPU, signal.SIGXFSZ, signal.SIGSEGV})

ErrorName = Literal[
    "pdf_encrypted",
    "pdf_invalid",
    "too_many_pages",
    "processing_resource_limit",
    "email_invalid",
    "email_too_complex",
]


class ExtractionError(Exception):
    """A permanent extraction failure; ``code`` is one of the document error codes."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Page(BaseModel):
    page: int = Field(ge=1)
    source: TextSource
    text: Annotated[str, Field(max_length=MAX_PAGE_TEXT)]


class _Attachment(BaseModel):
    position: int = Field(ge=1, le=10_000)
    filename: Annotated[str, Field(max_length=255)] | None
    content_type: Annotated[str, Field(max_length=127)]
    size_bytes: int = Field(ge=0)
    sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    supported: bool
    path: str | None = None


class _Success(BaseModel):
    pages: list[_Page] = Field(max_length=100_000)
    ocr_pdf: bool
    versions: dict[str, Annotated[str, Field(max_length=64)]] = Field(max_length=8)
    body_pdf: bool = False
    attachments: list[_Attachment] = Field(default_factory=list, max_length=1000)


class _Failure(BaseModel):
    error: ErrorName


@dataclass(frozen=True)
class ExtractedPage:
    page: int
    source: TextSource
    text: str


@dataclass(frozen=True)
class ExtractedAttachment:
    position: int
    filename: str | None
    content_type: str
    size_bytes: int
    sha256: str
    supported: bool
    path: Path | None  # the decoded PDF in the work directory, for supported attachments


@dataclass(frozen=True)
class Extraction:
    pages: list[ExtractedPage]
    ocr_pdf: Path | None
    version: str
    languages: str
    body_pdf: Path | None = None
    attachments: tuple[ExtractedAttachment, ...] = ()


def _sandbox_env(work_dir: Path) -> dict[str, str]:
    """A minimal environment: no secrets (database URL, keys) reach the subprocess."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "HOME": str(work_dir),
        "TMPDIR": str(work_dir),
        "OMP_THREAD_LIMIT": "1",  # Tesseract: one thread per job
    }
    # Test coverage of the subprocess (harmless outside tests).
    env |= {k: v for k, v in os.environ.items() if k.startswith("COVERAGE_")}
    return env


def limits_for(settings: Settings) -> dict[str, int]:
    return {
        "memory_bytes": settings.ocr_memory_mb * 1024 * 1024,
        "cpu_seconds": settings.ocr_timeout_seconds,
        "file_bytes": max(4 * settings.upload_max_mb, 256) * 1024 * 1024,
        "max_processes": settings.ocr_max_processes,
    }


def extraction_version(versions: dict[str, str], languages: str) -> str:
    material = json.dumps(
        {"versions": versions, "languages": languages, "min_chars": MIN_NATIVE_CHARS},
        sort_keys=True,
    )
    return hashlib.sha256(material.encode()).hexdigest()[:16]


async def extract_text(
    input_path: Path, work_dir: Path, settings: Settings, *, kind: FileKind = FileKind.PDF
) -> Extraction:
    """Run the sandbox on ``input_path``; ``work_dir`` must be an empty private directory."""
    await _sandbox(
        {
            "mode": kind.value,
            "input": str(input_path),
            "work_dir": str(work_dir),
            "languages": settings.ocr_languages,
            "max_pages": settings.ocr_max_pages,
            "max_attachment_bytes": settings.upload_max_mb * 1024 * 1024,
            "font_path": str(settings.body_font),
            "limits": limits_for(settings),
        },
        work_dir,
        settings,
    )
    return _read_result(work_dir, settings.ocr_languages)


# Page images for OCR models (0.8.0, ADR-0023): enough detail for small print, bounded size.
RENDER_DPI: Final = 200
RENDER_MAX_SIDE: Final = 2400


class _Rendered(BaseModel):
    rendered: Annotated[list[int], Field(max_length=10_000)]


async def render_pages(
    input_path: Path, work_dir: Path, settings: Settings, pages: list[int]
) -> list[tuple[int, Path]]:
    """PNG images of ``pages`` of a PDF, rendered in the sandbox; ``work_dir`` must be an
    empty private directory. Pages that do not exist are skipped."""
    await _sandbox(
        {
            "mode": "render",
            "input": str(input_path),
            "work_dir": str(work_dir),
            "pages": pages,
            "dpi": RENDER_DPI,
            "max_side": RENDER_MAX_SIDE,
            "limits": limits_for(settings),
        },
        work_dir,
        settings,
    )
    result_path = work_dir / RESULT_FILE
    if not result_path.is_file() or result_path.stat().st_size > MAX_RESULT_BYTES:
        raise ExtractionError("processing_resource_limit")
    raw = result_path.read_bytes()
    try:
        raise ExtractionError(_Failure.model_validate_json(raw).error)
    except ValidationError:
        pass
    try:
        rendered = _Rendered.model_validate_json(raw).rendered
    except ValidationError:
        msg = "render subprocess returned an invalid result"
        raise RuntimeError(msg) from None
    # Only the names the worker expects are used; nothing else from the subprocess.
    found = [(number, work_dir / f"page-{number}.png") for number in rendered if number in pages]
    return [(number, path) for number, path in found if path.is_file()]


async def _sandbox(request: dict[str, object], work_dir: Path, settings: Settings) -> None:
    request_file = work_dir / "request.json"
    request_file.write_text(json.dumps(request), encoding="utf-8")
    process = await asyncio.create_subprocess_exec(
        *SANDBOX_COMMAND,
        str(request_file),
        cwd=work_dir,
        env=_sandbox_env(work_dir),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,  # own process group: a timeout kills Tesseract as well
    )
    try:
        _, stderr = await asyncio.wait_for(
            process.communicate(), timeout=settings.ocr_timeout_seconds
        )
    except TimeoutError:
        _kill_group(process.pid)
        await process.wait()
        raise ExtractionError("processing_timeout") from None
    finally:
        _kill_group(process.pid)  # leftovers of a finished or failed run

    if process.returncode != 0:
        await log.awarning(
            "sandbox subprocess failed",
            returncode=process.returncode,
            stderr=stderr.decode("utf-8", "replace")[-MAX_STDERR_LOG:],
        )
        if process.returncode is not None and -process.returncode in _LIMIT_SIGNALS:
            raise ExtractionError("processing_resource_limit")
        msg = f"sandbox subprocess exited with {process.returncode}"
        raise RuntimeError(msg)  # unexpected: retried by the job


def _kill_group(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):  # the group is already gone
        os.killpg(pid, signal.SIGKILL)


def _read_result(work_dir: Path, languages: str) -> Extraction:
    result_path = work_dir / RESULT_FILE
    if not result_path.is_file() or result_path.stat().st_size > MAX_RESULT_BYTES:
        raise ExtractionError("processing_resource_limit")
    raw = result_path.read_bytes()
    try:
        failure = _Failure.model_validate_json(raw)
    except ValidationError:
        pass
    else:
        raise ExtractionError(failure.error)
    try:
        success = _Success.model_validate_json(raw)
    except ValidationError:
        msg = "extraction subprocess returned an invalid result"
        raise RuntimeError(msg) from None
    pages = [
        # PostgreSQL text cannot hold NUL characters.
        ExtractedPage(page=p.page, source=p.source, text=p.text.replace("\x00", ""))
        for p in success.pages
    ]
    ocr_pdf = work_dir / OCR_FILE
    body_pdf = work_dir / BODY_FILE
    return Extraction(
        pages=pages,
        ocr_pdf=ocr_pdf if success.ocr_pdf and ocr_pdf.is_file() else None,
        version=extraction_version(success.versions, languages),
        languages=languages,
        body_pdf=body_pdf if success.body_pdf and body_pdf.is_file() else None,
        attachments=tuple(_attachment(work_dir, item) for item in success.attachments),
    )


def _attachment(work_dir: Path, item: _Attachment) -> ExtractedAttachment:
    # Only the name the worker expects is accepted: no path from the subprocess is trusted.
    expected = work_dir / f"attachment-{item.position}.pdf"
    usable = item.supported and item.path == expected.name and expected.is_file()
    return ExtractedAttachment(
        position=item.position,
        filename=item.filename,
        content_type=item.content_type,
        size_bytes=item.size_bytes,
        sha256=item.sha256,
        supported=usable,
        path=expected if usable else None,
    )
