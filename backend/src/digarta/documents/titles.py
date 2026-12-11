"""Generic file names and the title of a suggestion (0.8.0, topic "Dokumenten Name").

The AI proposes a title with every suggestion. It replaces the starting title only when that
one says nothing: a generic file name from a scanner, a scan app or a camera (``scan_001``,
``IMG_1234``, ``20261208_001``, ``Scanned Document 8 Dec 2026``). A meaningful file name, or a
title the user, the chat or Paperless-ngx set, stays; the AI title is then offered as an
alternative. The decision is deterministic and needs no AI. The original file name is never
changed.
"""

import re
from pathlib import Path
from typing import Final

_KEYWORDS: Final = (
    r"scan(?:ned)?(?: document| doc)?|gescannte?s? dokument|scansnap|scanpush|cam ?scanner"
    r"|adobe scan|genius scan|scanner|document|dokument|doc|file|datei|pdf|image|img|bild"
    r"|photo|foto|picture|untitled|unbenannt|unnamed|ohne titel|new document|neues dokument"
    r"|page|seite|screenshot|bildschirmfoto|whatsapp image|dsc|dscn|dcim|pxl|mvimg|print|druck"
)
_DATE_WORDS: Final = (
    r"jan\w*|feb\w*|m[aä]r\w*|apr\w*|ma[iy]|jun\w*|jul\w*|aug\w*|sep\w*|o[ck]t\w*|nov\w*"
    r"|de[cz]\w*|at|um|am|uhr|pm"
)
_GENERIC: Final = re.compile(
    rf"^(?:(?:{_KEYWORDS})(?:\s|\d|[.,:]|(?:{_DATE_WORDS})\b)*|[\d\s.,:]+|[0-9a-f]{{8,}}[0-9a-f\s]*)$"
)


def _normalised(filename: str) -> str:
    stem = Path(filename).stem if "." in filename else filename
    stem = stem.casefold()
    for separator in "_-+()[]":
        stem = stem.replace(separator, " ")
    return " ".join(stem.split())


def generic_name(filename: str | None) -> bool:
    """True if the file name says nothing about the document."""
    if not filename:
        return True
    name = _normalised(filename)
    return not name or _GENERIC.fullmatch(name) is not None


KEEP_ORIGINS: Final = frozenset({"manual", "chat", "paperless"})


def keep_title(title: str, origin: str | None, filename: str | None, filename_title: str) -> bool:
    """Whether a suggestion keeps the current ``title`` (and offers the AI title instead).

    Kept: a title the user, the chat or Paperless-ngx set, and a starting title taken from a
    meaningful file name. Replaced: a generic file name and titles from the AI or rules."""
    if origin in KEEP_ORIGINS:
        return True
    from_filename = origin == "filename" or (origin is None and title == filename_title)
    return from_filename and not generic_name(filename)
