"""Display names from untrusted sources (uploads, e-mail attachments). Never used for paths."""

import unicodedata
from typing import Final

MAX_FILENAME_LENGTH: Final = 255


def sanitize_filename(name: str | None) -> str | None:
    """Display name only: base name, NFC, no control or format characters, bounded length."""
    if name is None:
        return None
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(
        c for c in unicodedata.normalize("NFC", base) if not unicodedata.category(c).startswith("C")
    ).strip()
    if cleaned in {"", ".", ".."}:
        return None
    return cleaned[:MAX_FILENAME_LENGTH]
