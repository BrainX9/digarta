"""The extraction sandbox: in-process logic plus real subprocess runs with limits (#21)."""

import asyncio
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from digarta.core.config import Settings
from digarta.processing import runner, sandbox
from digarta.processing.models import TextSource
from digarta.processing.runner import ExtractionError, extract_text
from digarta.processing.sandbox import SandboxError, extract
from tests.pdfs import decompression_bomb, encrypted_pdf, text_pdf

NATIVE = "Synthetic native page with enough characters to count as text."
HAS_TESSERACT = shutil.which("tesseract") is not None


@pytest.fixture
def work(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir(mode=0o700)
    return path


@pytest.fixture
def limited(settings: Settings) -> Settings:
    # The test user's process count can exceed the production default.
    return settings.model_copy(update={"ocr_max_processes": 65536})


def write(tmp_path: Path, data: bytes, name: str = "in.pdf") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_native_pages_need_no_ocr(tmp_path: Path, work: Path) -> None:
    result = extract(write(tmp_path, text_pdf(NATIVE, NATIVE)), work, languages="deu", max_pages=5)
    assert [(p["page"], p["source"]) for p in result["pages"]] == [(1, "native"), (2, "native")]
    assert NATIVE in result["pages"][0]["text"]
    assert result["ocr_pdf"] is False
    assert set(result["versions"]) == {"pypdf"}


def test_pages_without_text_go_to_ocr(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: dict[str, Any] = {}

    def fake_ocr(source: Path, target: Path, **options: Any) -> None:
        calls.update(options)
        target.write_bytes(text_pdf(NATIVE, "Recognised synthetic scan text page two.", "x"))

    import ocrmypdf

    monkeypatch.setattr(ocrmypdf, "ocr", fake_ocr)
    monkeypatch.setattr(sandbox, "_tesseract_version", lambda: "5.5.0")
    source = write(tmp_path, text_pdf(NATIVE, "", "short"))
    result = extract(source, work, languages="deu+eng", max_pages=5)
    assert [(p["page"], p["source"]) for p in result["pages"]] == [
        (1, "native"),
        (2, "ocr"),
        (3, "ocr"),  # fewer than 20 visible characters counts as "no text"
    ]
    assert "Recognised synthetic scan" in result["pages"][1]["text"]
    assert result["ocr_pdf"] is True
    assert result["versions"]["tesseract"] == "5.5.0"
    assert calls["pages"] == "2,3"
    assert calls["language"] == ["deu", "eng"]
    assert (calls["jobs"], calls["output_type"], calls["force_ocr"]) == (1, "pdf", True)


@pytest.mark.parametrize(
    ("error", "code"),
    [("EncryptedPdfError", "pdf_encrypted"), ("InputFileError", "pdf_invalid")],
)
def test_ocr_errors_are_mapped(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, error: str, code: str
) -> None:
    import ocrmypdf
    from ocrmypdf import exceptions

    def failing(*_: Any, **__: Any) -> None:
        raise getattr(exceptions, error)()

    monkeypatch.setattr(ocrmypdf, "ocr", failing)
    with pytest.raises(SandboxError) as raised:
        extract(write(tmp_path, text_pdf("")), work, languages="deu", max_pages=5)
    assert raised.value.code == code


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (encrypted_pdf("user-secret"), "pdf_encrypted"),
        (b"%PDF-1.7\nnot really a pdf\n%%EOF\n", "pdf_invalid"),
        (b"%PDF-1.7\n1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n" * 3, "pdf_invalid"),
    ],
)
def test_unreadable_pdfs(tmp_path: Path, work: Path, data: bytes, code: str) -> None:
    with pytest.raises(SandboxError) as raised:
        extract(write(tmp_path, data), work, languages="deu", max_pages=5)
    assert raised.value.code == code


def test_owner_password_only_is_readable(tmp_path: Path, work: Path) -> None:
    result = extract(write(tmp_path, encrypted_pdf("")), work, languages="deu", max_pages=5)
    assert "Secret synthetic content" in result["pages"][0]["text"]


def test_page_limit(tmp_path: Path, work: Path) -> None:
    with pytest.raises(SandboxError) as raised:
        extract(write(tmp_path, text_pdf(*[NATIVE] * 6)), work, languages="deu", max_pages=5)
    assert raised.value.code == "too_many_pages"


def test_apply_limits_only_tightens(monkeypatch: pytest.MonkeyPatch) -> None:
    import resource

    applied: dict[int, tuple[int, int]] = {}
    current = {resource.RLIMIT_NPROC: (100, 100)}
    monkeypatch.setattr(
        resource, "getrlimit", lambda kind: current.get(kind, (-1, resource.RLIM_INFINITY))
    )
    monkeypatch.setattr(resource, "setrlimit", lambda kind, value: applied.__setitem__(kind, value))
    sandbox.apply_limits(
        {"memory_bytes": 10, "cpu_seconds": 20, "file_bytes": 30, "max_processes": 5000}
    )
    assert applied[resource.RLIMIT_AS] == (10, 10)
    assert applied[resource.RLIMIT_CPU] == (20, 20)
    assert applied[resource.RLIMIT_NPROC] == (100, 100)  # never above the existing hard limit
    assert applied[resource.RLIMIT_CORE] == (0, 0)


async def test_subprocess_extracts_native_text(
    tmp_path: Path, work: Path, limited: Settings
) -> None:
    extraction = await extract_text(write(tmp_path, text_pdf(NATIVE)), work, limited)
    assert [(p.page, p.source) for p in extraction.pages] == [(1, TextSource.NATIVE)]
    assert extraction.ocr_pdf is None
    assert len(extraction.version) == 16
    assert extraction.languages == "deu+eng"


async def test_subprocess_reports_permanent_errors(
    tmp_path: Path, work: Path, limited: Settings
) -> None:
    with pytest.raises(ExtractionError) as raised:
        await extract_text(write(tmp_path, encrypted_pdf("pw")), work, limited)
    assert raised.value.code == "pdf_encrypted"


@pytest.mark.parametrize(
    ("expanded_mb", "memory_mb"),
    [
        (70, 256),  # below pypdf's 75 MB stream limit: the sandbox memory limit stops it
        (500, 768),  # above it: pypdf's own decompression limit stops it
    ],
)
async def test_decompression_bombs_are_contained(
    tmp_path: Path, work: Path, limited: Settings, expanded_mb: int, memory_mb: int
) -> None:
    """A file of a few hundred KB that inflates enormously never reaches the worker."""
    bomb = write(tmp_path, decompression_bomb(expanded_mb))
    assert bomb.stat().st_size < 2 * 1024 * 1024
    tight = limited.model_copy(update={"ocr_memory_mb": memory_mb})
    with pytest.raises(ExtractionError) as raised:
        await extract_text(bomb, work, tight)
    assert raised.value.code == "processing_resource_limit"


async def test_page_limit_through_the_subprocess(
    tmp_path: Path, work: Path, limited: Settings
) -> None:
    many = write(tmp_path, text_pdf(*[NATIVE] * 12))
    with pytest.raises(ExtractionError) as raised:
        await extract_text(many, work, limited.model_copy(update={"ocr_max_pages": 10}))
    assert raised.value.code == "too_many_pages"


def _fake(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(runner, "SANDBOX_COMMAND", (sys.executable, "-c", code))


async def test_timeout_kills_the_process_group(
    tmp_path: Path, work: Path, limited: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid_file = tmp_path / "child.pid"
    _fake(
        monkeypatch,
        "import subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(pid_file)!r}, 'w').write(str(child.pid)); time.sleep(60)",
    )
    fast = limited.model_copy(update={"ocr_timeout_seconds": 2})
    with pytest.raises(ExtractionError) as raised:
        await extract_text(tmp_path / "in.pdf", work, fast)
    assert raised.value.code == "processing_timeout"
    child = int(pid_file.read_text())
    assert await _gone(child)  # Tesseract-like children die with the group


async def _gone(pid: int) -> bool:
    """SIGKILL is delivered at once, but the exit can take a moment."""
    for _ in range(50):
        if not await asyncio.to_thread(_alive, pid):
            return True
        await asyncio.sleep(0.1)
    return False


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
    except FileNotFoundError, ProcessLookupError:  # gone, also while the file is read
        return False
    return state != "Z"  # a zombie has already exited


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("import os, signal; os.kill(os.getpid(), signal.SIGXCPU)", "processing_resource_limit"),
        ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", "processing_resource_limit"),
        ("pass", "processing_resource_limit"),  # exited without a result
    ],
)
async def test_limit_signals_and_missing_results(
    tmp_path: Path,
    work: Path,
    limited: Settings,
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    expected: str,
) -> None:
    _fake(monkeypatch, code)
    with pytest.raises(ExtractionError) as raised:
        await extract_text(tmp_path / "in.pdf", work, limited)
    assert raised.value.code == expected


async def test_unexpected_exit_is_retryable(
    tmp_path: Path, work: Path, limited: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake(monkeypatch, "raise SystemExit(3)")
    with pytest.raises(RuntimeError, match="exited with 3"):
        await extract_text(tmp_path / "in.pdf", work, limited)


@pytest.mark.parametrize(
    "result",
    [
        {"pages": [{"page": 0, "source": "native", "text": "x"}], "ocr_pdf": False, "versions": {}},
        {"pages": [{"page": 1, "source": "magic", "text": "x"}], "ocr_pdf": False, "versions": {}},
        {"error": "something_else"},
        "not json",
    ],
)
async def test_invalid_results_are_rejected(
    tmp_path: Path,
    work: Path,
    limited: Settings,
    monkeypatch: pytest.MonkeyPatch,
    result: object,
) -> None:
    payload = result if isinstance(result, str) else json.dumps(result)
    _fake(monkeypatch, f"open('result.json', 'w').write({payload!r})")
    with pytest.raises(RuntimeError, match="invalid result"):
        await extract_text(tmp_path / "in.pdf", work, limited)


async def test_results_are_cleaned_and_size_limited(
    tmp_path: Path, work: Path, limited: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = {
        "pages": [{"page": 1, "source": "ocr", "text": "a\u0000b"}],
        "ocr_pdf": True,  # claimed, but no file: ignored
        "versions": {"pypdf": "x"},
    }
    _fake(monkeypatch, f"open('result.json', 'w').write({json.dumps(result)!r})")
    extraction = await extract_text(tmp_path / "in.pdf", work, limited)
    assert extraction.pages[0].text == "ab"  # PostgreSQL text cannot hold NUL
    assert extraction.ocr_pdf is None

    monkeypatch.setattr(runner, "MAX_RESULT_BYTES", 10)
    with pytest.raises(ExtractionError) as raised:
        await extract_text(tmp_path / "in.pdf", work, limited)
    assert raised.value.code == "processing_resource_limit"


def test_sandbox_environment_carries_no_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DIGARTA_DATABASE_URL", "postgresql+psycopg://u:secret@db/x")
    env = runner._sandbox_env(tmp_path)
    assert not any(key.startswith("DIGARTA_") for key in env)
    assert env["OMP_THREAD_LIMIT"] == "1"


@pytest.mark.skipif(not HAS_TESSERACT, reason="Tesseract runs in the image check (ocr-selftest)")
async def test_real_ocr_selftest(limited: Settings) -> None:
    from digarta.processing.selftest import run_selftest

    assert await run_selftest(limited) == []


def test_pdf_without_pages_is_invalid(tmp_path: Path, work: Path) -> None:
    import io

    from pypdf import PdfWriter

    empty = io.BytesIO()
    PdfWriter().write(empty)
    with pytest.raises(SandboxError) as raised:
        extract(write(tmp_path, empty.getvalue()), work, languages="deu", max_pages=5)
    assert raised.value.code == "pdf_invalid"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ("LimitReachedError", "processing_resource_limit"),  # pypdf's own decompression limits
        ("FileNotDecryptedError", "pdf_encrypted"),
    ],
)
def test_pypdf_errors_are_mapped(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, error: str, code: str
) -> None:
    import pypdf
    from pypdf import errors

    def failing(*_: Any, **__: Any) -> None:
        raise getattr(errors, error)("synthetic")

    monkeypatch.setattr(pypdf, "PdfReader", failing)
    with pytest.raises(SandboxError) as raised:
        extract(write(tmp_path, text_pdf(NATIVE)), work, languages="deu", max_pages=5)
    assert raised.value.code == code


def test_tesseract_version_comes_from_ocrmypdf(monkeypatch: pytest.MonkeyPatch) -> None:
    from ocrmypdf._exec import tesseract

    monkeypatch.setattr(tesseract, "version", lambda: "5.5.0")
    assert sandbox._tesseract_version() == "5.5.0"


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (None, None),
        (SandboxError("pdf_invalid"), {"error": "pdf_invalid"}),
        (MemoryError(), {"error": "processing_resource_limit"}),
    ],
)
def test_main_writes_the_result(
    tmp_path: Path,
    work: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: BaseException | None,
    expected: dict[str, Any] | None,
) -> None:
    def fake_extract(*_: Any, **__: Any) -> dict[str, Any]:
        if raised is not None:
            raise raised
        return {"pages": [], "ocr_pdf": False, "versions": {}}

    monkeypatch.setattr(sandbox, "apply_limits", lambda limits: None)  # not in the test process
    monkeypatch.setattr(sandbox, "extract", fake_extract)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "input": "in.pdf",
                "work_dir": str(work),
                "languages": "deu",
                "max_pages": 5,
                "limits": {},
            }
        )
    )
    assert sandbox.main([str(request)]) == 0
    result = json.loads((work / "result.json").read_text())
    assert result == (expected or {"pages": [], "ocr_pdf": False, "versions": {}})
