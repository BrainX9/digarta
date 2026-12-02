"""Server-generated storage paths below one data directory.

Layout (all paths derive from a document UUID, never from user input)::

    <root>/originals/<xx>/<document-id>.<pdf|eml>   write-once, mode 0440
    <root>/derived/<xx>/<document-id>/<name>        processing results
    <root>/tmp/<random>.part                        in-flight writes (same filesystem)

``<xx>`` are the last two hex digits of the UUID: random for UUIDv7, so directories stay small.
"""

import os
import re
import secrets
import uuid
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

DIR_MODE: Final = 0o750
_DERIVED_NAME: Final = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class FileKind(StrEnum):
    """Accepted original formats; the value is the file extension."""

    PDF = "pdf"
    EML = "eml"


class UnsafePathError(ValueError):
    """A path would leave the data directory or pass through a symbolic link."""


class StorageUnavailableError(RuntimeError):
    """The data directory is missing or not writable."""


@dataclass(frozen=True)
class StorageLayout:
    root: Path

    @property
    def originals(self) -> Path:
        return self.root / "originals"

    @property
    def derived(self) -> Path:
        return self.root / "derived"

    @property
    def tmp(self) -> Path:
        return self.root / "tmp"

    def original_path(self, document_id: uuid.UUID, kind: FileKind) -> Path:
        document_id = _require_uuid(document_id)
        return self.checked(
            self.originals / _shard(document_id) / f"{document_id}.{FileKind(kind).value}"
        )

    def derived_dir(self, document_id: uuid.UUID) -> Path:
        document_id = _require_uuid(document_id)
        return self.checked(self.derived / _shard(document_id) / str(document_id))

    def derived_path(self, document_id: uuid.UUID, name: str) -> Path:
        if not isinstance(name, str) or not _DERIVED_NAME.fullmatch(name) or ".." in name:
            msg = f"invalid derived file name: {name!r}"
            raise UnsafePathError(msg)
        return self.checked(self.derived_dir(document_id) / name)

    def new_tmp_path(self) -> Path:
        return self.tmp / f"{secrets.token_hex(16)}.part"

    def checked(self, path: Path) -> Path:
        """Refuse paths outside the root and existing symlinks on the way down."""
        try:
            relative = path.relative_to(self.root)
        except ValueError:
            msg = "path outside the data directory"
            raise UnsafePathError(msg) from None
        current = self.root
        for part in relative.parts:
            if part in {"", ".", ".."}:
                msg = "path outside the data directory"
                raise UnsafePathError(msg)
            current /= part
            if current.is_symlink():
                msg = "symbolic links are not allowed in the data directory"
                raise UnsafePathError(msg)
        return path

    def ensure(self) -> None:
        """Create the directory structure and check that it is writable."""
        try:
            for directory in (self.originals, self.derived, self.tmp):
                if directory.is_symlink():
                    msg = f"{directory} must not be a symbolic link"
                    raise StorageUnavailableError(msg)
                directory.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
            probe = self.new_tmp_path()
            fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            probe.unlink()
        except OSError as exc:
            msg = f"data directory {self.root} is not writable by uid {os.getuid()}: {exc.strerror}"
            raise StorageUnavailableError(msg) from exc

    def is_ready(self) -> bool:
        return all(
            directory.is_dir() and not directory.is_symlink() and os.access(directory, os.W_OK)
            for directory in (self.originals, self.derived, self.tmp)
        )


def _require_uuid(value: object) -> uuid.UUID:
    if not isinstance(value, uuid.UUID):
        msg = "document id must be a UUID"
        raise UnsafePathError(msg)
    return value


def _shard(document_id: uuid.UUID) -> str:
    return document_id.hex[-2:]
