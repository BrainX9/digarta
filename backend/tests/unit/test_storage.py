"""Storage layout: server-generated paths, write-once originals, hashing, deletion."""

import hashlib
import os
import stat
import time
import uuid
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

import pytest

from digarta.storage import files
from digarta.storage.files import (
    FileTooLargeError,
    OriginalExistsError,
    OriginalModifiedError,
    StorageFullError,
    delete_document_files,
    open_original,
    purge_stale_tmp,
    store_derived,
    store_original,
    verify_original,
)
from digarta.storage.layout import FileKind, StorageLayout, StorageUnavailableError, UnsafePathError

PDF = b"%PDF-1.7\n% synthetic test document\n" + bytes(range(256)) * 64
MB = 1024 * 1024
DOC = uuid.UUID("01a235de-6fcb-701a-9286-ac306f200b27")


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


def _parts(data: bytes, size: int = 4096) -> Iterable[bytes]:
    return [data[i : i + size] for i in range(0, len(data), size)]


@pytest.fixture
def layout(data_dir: Path) -> StorageLayout:
    return StorageLayout(data_dir)


async def _store(layout: StorageLayout, data: bytes = PDF, **kwargs: Any) -> files.StoredFile:
    options = {"max_bytes": 10 * MB, "min_free_bytes": 0} | kwargs
    return await store_original(layout, DOC, FileKind.PDF, _chunks(*_parts(data)), **options)


def _tmp_entries(layout: StorageLayout) -> list[str]:
    return os.listdir(layout.tmp)


def test_paths_are_derived_from_the_uuid(layout: StorageLayout) -> None:
    assert layout.original_path(DOC, FileKind.PDF) == (
        layout.root / "originals" / "27" / f"{DOC}.pdf"
    )
    assert layout.original_path(DOC, FileKind.EML).name == f"{DOC}.eml"
    assert layout.derived_path(DOC, "page-0001.txt") == (
        layout.root / "derived" / "27" / str(DOC) / "page-0001.txt"
    )


@pytest.mark.parametrize("value", [str(DOC), "../etc", DOC.int, None])
def test_document_id_must_be_a_uuid(layout: StorageLayout, value: object) -> None:
    with pytest.raises(UnsafePathError):
        layout.original_path(value, FileKind.PDF)  # type: ignore[arg-type]
    with pytest.raises(UnsafePathError):
        layout.derived_dir(value)  # type: ignore[arg-type]


def test_kind_must_be_known(layout: StorageLayout) -> None:
    with pytest.raises(ValueError, match="exe"):
        layout.original_path(DOC, "exe")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "name",
    [
        "../secret",
        "..",
        ".",
        "a/b",
        "/etc/passwd",
        "a\x00b",
        "Page.txt",
        "seite-ä.txt",
        "-leading-dash",
        ".hidden",
        "a..b",
        "",
        "x" * 65,
        "ocr.pdf\n",
        123,
    ],
)
def test_unsafe_derived_names_are_rejected(layout: StorageLayout, name: Any) -> None:
    with pytest.raises(UnsafePathError):
        layout.derived_path(DOC, name)


def test_paths_outside_the_root_are_rejected(layout: StorageLayout, tmp_path: Path) -> None:
    with pytest.raises(UnsafePathError):
        layout.checked(tmp_path / "elsewhere")
    with pytest.raises(UnsafePathError):
        layout.checked(layout.root / "originals" / ".." / ".." / "x")


def test_symlinked_directories_are_rejected(layout: StorageLayout, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    shard = layout.derived / "27"
    shard.mkdir()
    (shard / str(DOC)).symlink_to(outside)
    with pytest.raises(UnsafePathError, match="symbolic"):
        layout.derived_path(DOC, "ocr.pdf")


async def test_store_original_hashes_and_protects_the_file(layout: StorageLayout) -> None:
    stored = await _store(layout)
    assert stored.sha256 == hashlib.sha256(PDF).hexdigest()
    assert stored.size == len(PDF)
    path = layout.original_path(DOC, FileKind.PDF)
    assert path.read_bytes() == PDF
    assert stat.S_IMODE(path.stat().st_mode) == 0o440
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o750
    assert _tmp_entries(layout) == []


async def test_originals_are_write_once(layout: StorageLayout) -> None:
    await _store(layout)
    with pytest.raises(OriginalExistsError):
        await _store(layout, b"%PDF-1.7 replacement")
    assert layout.original_path(DOC, FileKind.PDF).read_bytes() == PDF
    assert _tmp_entries(layout) == []


async def test_size_limit_leaves_nothing_behind(layout: StorageLayout) -> None:
    with pytest.raises(FileTooLargeError) as raised:
        await _store(layout, max_bytes=len(PDF) - 1)
    assert raised.value.max_bytes == len(PDF) - 1
    assert not layout.original_path(DOC, FileKind.PDF).exists()
    assert _tmp_entries(layout) == []
    assert (await _store(layout, max_bytes=len(PDF))).size == len(PDF)  # exact limit is fine


async def test_interrupted_upload_leaves_nothing_behind(layout: StorageLayout) -> None:
    async def broken() -> AsyncIterator[bytes]:
        yield PDF[:100]
        raise ConnectionResetError

    with pytest.raises(ConnectionResetError):
        await store_original(layout, DOC, FileKind.PDF, broken(), max_bytes=MB, min_free_bytes=0)
    assert not layout.original_path(DOC, FileKind.PDF).exists()
    assert _tmp_entries(layout) == []


async def test_low_disk_space_refuses_writes(layout: StorageLayout) -> None:
    usage = os.statvfs(layout.root)
    free = usage.f_bavail * usage.f_frsize
    with pytest.raises(StorageFullError):
        await _store(layout, min_free_bytes=free + 1024 * MB)
    assert _tmp_entries(layout) == []


async def test_tampered_original_is_detected(layout: StorageLayout) -> None:
    stored = await _store(layout)
    await verify_original(layout, DOC, FileKind.PDF, stored.sha256)
    await verify_original(layout, DOC, FileKind.PDF, stored.sha256.upper())
    path = layout.original_path(DOC, FileKind.PDF)
    path.chmod(0o640)
    path.write_bytes(PDF.replace(b"synthetic", b"SYNTHETIC"))
    with pytest.raises(OriginalModifiedError):
        await verify_original(layout, DOC, FileKind.PDF, stored.sha256)


async def test_missing_original_cannot_be_verified(layout: StorageLayout) -> None:
    with pytest.raises(FileNotFoundError):
        await verify_original(layout, DOC, FileKind.PDF, "0" * 64)


async def test_original_is_opened_read_only_and_not_through_symlinks(
    layout: StorageLayout, tmp_path: Path
) -> None:
    await _store(layout)
    with open_original(layout, DOC, FileKind.PDF) as handle:
        assert handle.read() == PDF
        assert not handle.writable()
    other = uuid.UUID(int=DOC.int + 1)
    target = tmp_path / "planted.pdf"
    target.write_bytes(b"planted")
    link = layout.original_path(other, FileKind.PDF)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(target)
    with pytest.raises(UnsafePathError):
        open_original(layout, other, FileKind.PDF)


async def test_derived_files_can_be_replaced(layout: StorageLayout) -> None:
    options = {"max_bytes": MB, "min_free_bytes": 0}
    first = await store_derived(layout, DOC, "page-0001.txt", _chunks(b"first"), **options)
    second = await store_derived(layout, DOC, "page-0001.txt", _chunks(b"second"), **options)
    path = layout.derived_path(DOC, "page-0001.txt")
    assert path.read_bytes() == b"second"
    assert first.sha256 != second.sha256
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
    assert _tmp_entries(layout) == []


async def test_delete_removes_every_file_and_is_idempotent(layout: StorageLayout) -> None:
    await _store(layout)
    options = {"max_bytes": MB, "min_free_bytes": 0}
    for name in ("ocr.pdf", "page-0001.txt", "preview-0001.webp"):
        await store_derived(layout, DOC, name, _chunks(b"derived"), **options)
    other = uuid.UUID(int=DOC.int + 256)  # same shard, different document
    await store_original(layout, other, FileKind.EML, _chunks(b"From: a@example.org"), **options)

    await delete_document_files(layout, DOC)
    assert not layout.original_path(DOC, FileKind.PDF).exists()
    assert not layout.derived_dir(DOC).exists()
    assert layout.original_path(other, FileKind.EML).exists()
    await delete_document_files(layout, DOC)  # second call is a no-op


def test_purge_stale_tmp(layout: StorageLayout, tmp_path: Path) -> None:
    now = time.time()
    old, fresh, other = (layout.tmp / n for n in ("old.part", "fresh.part", "keep.txt"))
    for path in (old, fresh, other):
        path.write_bytes(b"x")
    os.utime(old, (now - 7200, now - 7200))
    os.utime(other, (now - 7200, now - 7200))
    outside = tmp_path / "outside.part"
    outside.write_bytes(b"x")
    os.utime(outside, (now - 7200, now - 7200))
    (layout.tmp / "link.part").symlink_to(outside)
    assert purge_stale_tmp(layout, older_than_seconds=3600, now=now) == 1
    assert sorted(os.listdir(layout.tmp)) == ["fresh.part", "keep.txt", "link.part"]
    assert outside.exists()
    assert purge_stale_tmp(layout, older_than_seconds=0) == 1  # default clock: fresh is gone


def test_ensure_creates_the_layout(tmp_path: Path) -> None:
    layout = StorageLayout(tmp_path / "new")
    layout.ensure()
    for directory in (layout.originals, layout.derived, layout.tmp):
        assert directory.is_dir()
    assert layout.is_ready()
    assert os.listdir(layout.tmp) == []


def test_ensure_refuses_symlinked_subdirectories(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (root / "originals").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(StorageUnavailableError, match="symbolic"):
        StorageLayout(root).ensure()
    assert not StorageLayout(root).is_ready()


def test_ensure_reports_unwritable_directory(tmp_path: Path) -> None:
    root = tmp_path / "readonly"
    root.mkdir()
    root.chmod(0o500)
    try:
        with pytest.raises(StorageUnavailableError, match="not writable"):
            StorageLayout(root / "data").ensure()
    finally:
        root.chmod(0o700)


def test_missing_layout_is_not_ready(tmp_path: Path) -> None:
    assert not StorageLayout(tmp_path / "missing").is_ready()
