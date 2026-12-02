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
from digarta.processing.sandbox import MIN_NATIVE_CHARS, OCR_FILE, RESULT_FILE

log = structlog.get_logger(__name__)

# ``-I``: isolated mode, no environment variables or user site-packages influence Python.
SANDBOX_COMMAND: Final = (sys.executable, "-I", "-m", "digarta.processing.sandbox")
MAX_RESULT_BYTES: Final = 64 * 1024 * 1024
MAX_PAGE_TEXT: Final = 1_000_000
MAX_STDERR_LOG: Final = 2000
# Signals that mean "a resource limit was hit": SIGKILL (memory/OOM), SIGXCPU and SIGXFSZ.
_LIMIT_SIGNALS: Final = frozenset({signal.SIGKILL, signal.SIGXCPU, signal.SIGXFSZ, signal.SIGSEGV})

ErrorName = Literal["pdf_encrypted", "pdf_invalid", "too_many_pages", "processing_resource_limit"]


class ExtractionError(Exception):
    """A permanent extraction failure; ``code`` is one of the document error codes."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Page(BaseModel):
    page: int = Field(ge=1)
    source: TextSource
    text: Annotated[str, Field(max_length=MAX_PAGE_TEXT)]


class _Success(BaseModel):
    pages: list[_Page] = Field(max_length=100_000)
    ocr_pdf: bool
    versions: dict[str, Annotated[str, Field(max_length=64)]] = Field(max_length=8)


class _Failure(BaseModel):
    error: ErrorName


@dataclass(frozen=True)
class ExtractedPage:
    page: int
    source: TextSource
    text: str


@dataclass(frozen=True)
class Extraction:
    pages: list[ExtractedPage]
    ocr_pdf: Path | None
    version: str
    languages: str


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


async def extract_text(input_path: Path, work_dir: Path, settings: Settings) -> Extraction:
    """Run the sandbox on ``input_path``; ``work_dir`` must be an empty private directory."""
    request = work_dir / "request.json"
    request.write_text(
        json.dumps(
            {
                "input": str(input_path),
                "work_dir": str(work_dir),
                "languages": settings.ocr_languages,
                "max_pages": settings.ocr_max_pages,
                "limits": limits_for(settings),
            }
        ),
        encoding="utf-8",
    )
    process = await asyncio.create_subprocess_exec(
        *SANDBOX_COMMAND,
        str(request),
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
            "extraction subprocess failed",
            returncode=process.returncode,
            stderr=stderr.decode("utf-8", "replace")[-MAX_STDERR_LOG:],
        )
        if process.returncode is not None and -process.returncode in _LIMIT_SIGNALS:
            raise ExtractionError("processing_resource_limit")
        msg = f"extraction subprocess exited with {process.returncode}"
        raise RuntimeError(msg)  # unexpected: retried by the job
    return _read_result(work_dir, settings.ocr_languages)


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
    return Extraction(
        pages=pages,
        ocr_pdf=ocr_pdf if success.ocr_pdf and ocr_pdf.is_file() else None,
        version=extraction_version(success.versions, languages),
        languages=languages,
    )
