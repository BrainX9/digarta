"""Comparing correspondent names locally (0.6.0, ADR-0016); standard library only."""

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Final

MAX_CANDIDATES: Final = 5
SIMILARITY: Final = 0.8
# Legal forms are ignored when comparing ("Muster GmbH" is similar to "Muster AG").
LEGAL_FORMS: Final = frozenset(
    {
        "ag", "co", "eg", "ek", "ev", "gbr", "gmbh", "inc", "kg", "kgaa", "llc", "ltd",
        "mbh", "ohg", "plc", "sa", "sarl", "se", "ug", "haftungsbeschrankt", "und", "&",
    }
)  # fmt: skip
_PUNCTUATION: Final = re.compile(r"[^\w&]+")


def exact_key(name: str) -> str:
    """Case and spacing do not matter; everything else does."""
    return " ".join(unicodedata.normalize("NFKC", name).casefold().split())


def _core(name: str) -> str:
    folded = unicodedata.normalize("NFKD", exact_key(name))
    plain = "".join(c for c in folded if not unicodedata.combining(c))
    words = _PUNCTUATION.sub(" ", plain.replace(".", "")).split()
    kept = [w for w in words if w not in LEGAL_FORMS]
    return " ".join(kept or words)


@dataclass(frozen=True)
class Match:
    exact: int | None
    similar: list[int] = field(default_factory=list)  # best first


def match(name: str, existing: Iterable[tuple[int, str]]) -> Match:
    """Compare a proposed name with known correspondents (``(id, name)``) locally."""
    key, core = exact_key(name), _core(name)
    scored: list[tuple[float, int]] = []
    for paperless_id, other in existing:
        if exact_key(other) == key:
            return Match(exact=paperless_id)
        other_core = _core(other)
        ratio = 1.0 if other_core == core else SequenceMatcher(None, core, other_core).ratio()
        if ratio >= SIMILARITY:
            scored.append((ratio, paperless_id))
    scored.sort(key=lambda s: (-s[0], s[1]))
    return Match(exact=None, similar=[pid for _, pid in scored[:MAX_CANDIDATES]])
