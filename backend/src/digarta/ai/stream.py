"""Read the ``reply`` text out of a JSON answer while it streams in (#35).

The chat answer is one JSON object ``{"reply": "...", "metadata": {...}}``. Providers stream it
as raw pieces; ``ReplyExtractor`` turns them into the decoded reply text as soon as it arrives,
so the user can watch it. The complete object is parsed and validated at the end anyway; the
streamed text is only for display.
"""

import re
from typing import Final

_START: Final = re.compile(r'"reply"\s*:\s*"')
_ESCAPES: Final = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class ReplyExtractor:
    def __init__(self) -> None:
        self._buffer = ""
        self._inside = False
        self._done = False
        self._high: int | None = None  # first half of a surrogate pair

    @property
    def done(self) -> bool:
        return self._done

    def feed(self, piece: str) -> str:
        """The newly decoded part of the reply in ``piece`` (may be empty)."""
        if self._done:
            return ""
        self._buffer += piece
        if not self._inside:
            match = _START.search(self._buffer)
            if match is None:
                return ""
            self._inside = True
            self._buffer = self._buffer[match.end() :]
        out: list[str] = []
        text = self._buffer
        i = 0
        while i < len(text):
            char = text[i]
            if char == '"':
                self._done = True
                i = len(text)
                break
            if char != "\\":
                out.append(char)
                i += 1
                continue
            if i + 1 >= len(text):
                break  # the escape continues in the next piece
            escape = text[i + 1]
            if escape != "u":
                out.append(_ESCAPES.get(escape, escape))
                i += 2
                continue
            if i + 6 > len(text):
                break
            try:
                code = int(text[i + 2 : i + 6], 16)
            except ValueError:
                self._done = True  # not JSON; the final parse reports it
                i = len(text)
                break
            i += 6
            out.append(self._code_point(code))
        self._buffer = text[i:]
        return "".join(out)

    def _code_point(self, code: int) -> str:
        if 0xD800 <= code < 0xDC00:
            self._high = code
            return ""
        if 0xDC00 <= code < 0xE000:
            high, self._high = self._high, None
            if high is None:
                return ""
            return chr(0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00))
        self._high = None
        return chr(code)
