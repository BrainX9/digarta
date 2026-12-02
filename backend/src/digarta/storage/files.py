"""Writing, reading, verifying and deleting stored files.

Writes stream into ``tmp/`` while hashing and counting, then publish atomically:
originals with ``link`` (fails if the target exists: write-once), derived files with
``replace``. Nothing is left behind when a write fails or exceeds its size limit.
Blocking file operations run in a worker thread.
"""

import asyncio
import hashlib
import hmac
import os
import shutil
import time
import uuid
from collections.abc import AsyncIterable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final

from digarta.storage.layout import DIR_MODE, FileKind, StorageLayout

ORIGINAL_MODE: Final = 0o440
DERIVED_MODE: Final = 0o640
_READ_CHUNK: Final = 1024 * 1024
_NOFOLLOW: Final = getattr(os, "O_NOFOLLOW", 0)


@dataclass(frozen=True)
class StoredFile:
    sha256: str
    size: int


class FileTooLargeError(ValueError):
    def __init__(self, max_bytes: int) -> None:
        super().__init__(f"file exceeds {max_bytes} bytes")
        self.max_bytes = max_bytes


class StorageFullError(OSError):
    """Less free space than the configured minimum."""


class OriginalExistsError(FileExistsError):
    """Originals are write-once."""


class OriginalModifiedError(RuntimeError):
    """The stored original no longer matches its recorded hash."""


async def store_original(
    layout: StorageLayout,
    document_id: uuid.UUID,
    kind: FileKind,
    chunks: AsyncIterable[bytes],
    *,
    max_bytes: int,
    min_free_bytes: int,
) -> StoredFile:
    target = layout.original_path(document_id, kind)
    return await _store(
        layout, target, chunks, max_bytes=max_bytes, min_free_bytes=min_free_bytes, replace=False
    )


async def store_derived(
    layout: StorageLayout,
    document_id: uuid.UUID,
    name: str,
    chunks: AsyncIterable[bytes],
    *,
    max_bytes: int,
    min_free_bytes: int,
) -> StoredFile:
    """Store or replace a derived file (processing may be retried)."""
    target = layout.derived_path(document_id, name)
    return await _store(
        layout, target, chunks, max_bytes=max_bytes, min_free_bytes=min_free_bytes, replace=True
    )


def check_free_space(layout: StorageLayout, min_free_bytes: int) -> None:
    if shutil.disk_usage(layout.root).free < min_free_bytes:
        msg = "not enough free space in the data directory"
        raise StorageFullError(msg)


async def _store(
    layout: StorageLayout,
    target: Path,
    chunks: AsyncIterable[bytes],
    *,
    max_bytes: int,
    min_free_bytes: int,
    replace: bool,
) -> StoredFile:
    await asyncio.to_thread(check_free_space, layout, min_free_bytes)
    tmp = layout.new_tmp_path()
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    digest = hashlib.sha256()
    size = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            async for chunk in chunks:
                size += len(chunk)
                if size > max_bytes:
                    raise FileTooLargeError(max_bytes)
                digest.update(chunk)
                await asyncio.to_thread(handle.write, chunk)
            await asyncio.to_thread(_flush, handle, ORIGINAL_MODE if not replace else DERIVED_MODE)
        await asyncio.to_thread(_publish, layout, tmp, target, replace=replace)
    finally:
        tmp.unlink(missing_ok=True)
    return StoredFile(sha256=digest.hexdigest(), size=size)


def _flush(handle: BinaryIO, mode: int) -> None:
    handle.flush()
    os.fsync(handle.fileno())
    os.fchmod(handle.fileno(), mode)


def _publish(layout: StorageLayout, tmp: Path, target: Path, *, replace: bool) -> None:
    target.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    layout.checked(target)  # re-check: no symlink may have appeared on the way
    if replace:
        os.replace(tmp, target)
    else:
        try:
            os.link(tmp, target, follow_symlinks=False)
        except FileExistsError:
            raise OriginalExistsError(str(target.name)) from None
    _fsync_dir(target.parent)


def _fsync_dir(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def open_original(layout: StorageLayout, document_id: uuid.UUID, kind: FileKind) -> BinaryIO:
    """Open an original read-only, never through a symbolic link. Blocking."""
    fd = os.open(layout.original_path(document_id, kind), os.O_RDONLY | _NOFOLLOW)
    return os.fdopen(fd, "rb")


def _sha256_of(layout: StorageLayout, document_id: uuid.UUID, kind: FileKind) -> str:
    digest = hashlib.sha256()
    with open_original(layout, document_id, kind) as handle:
        while chunk := handle.read(_READ_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


async def verify_original(
    layout: StorageLayout, document_id: uuid.UUID, kind: FileKind, expected_sha256: str
) -> None:
    """Raise ``OriginalModifiedError`` unless the original matches the recorded hash."""
    actual = await asyncio.to_thread(_sha256_of, layout, document_id, kind)
    if not hmac.compare_digest(actual, expected_sha256.lower()):
        msg = f"original of document {document_id} was modified"
        raise OriginalModifiedError(msg)


def _delete(layout: StorageLayout, document_id: uuid.UUID, kinds: tuple[FileKind, ...]) -> None:
    for kind in kinds:
        layout.original_path(document_id, kind).unlink(missing_ok=True)
    derived = layout.derived_dir(document_id)
    if derived.exists():
        shutil.rmtree(derived)


async def delete_document_files(layout: StorageLayout, document_id: uuid.UUID) -> None:
    """Remove the original (any kind) and all derived files of a document. Idempotent."""
    await asyncio.to_thread(_delete, layout, document_id, tuple(FileKind))


def purge_stale_tmp(
    layout: StorageLayout, *, older_than_seconds: float, now: float | None = None
) -> int:
    """Delete leftover ``*.part`` files from interrupted writes. Blocking; returns the count."""
    cutoff = (time.time() if now is None else now) - older_than_seconds
    removed = 0
    with os.scandir(layout.tmp) as entries:
        for entry in entries:
            if (
                entry.name.endswith(".part")
                and entry.is_file(follow_symlinks=False)
                and entry.stat(follow_symlinks=False).st_mtime < cutoff
            ):
                Path(entry.path).unlink(missing_ok=True)
                removed += 1
    return removed
