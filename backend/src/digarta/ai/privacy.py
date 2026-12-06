"""Privacy classes of documents and AI models (0.5.0, ADR-0014): the central policy.

Classes: 1 (green, strict), 2 (orange, medium), 3 (red, low). For a document the number is how
much protection it needs; for a model connection it is the protection the admin confirmed for
it. A model may receive data only if ``model_class <= data_class``. Data combined from several
sources needs the strictest (lowest) class of them.

Deterministic and fail-safe: an unclassified model never receives document data, and an unknown
or missing data class counts as class 1. Nothing here depends on document content or on an AI
answer. Callers check right before every transfer (ADR-0014 §Enforcement); a later version can
derive a document's class from rules without changing this module.
"""

from enum import IntEnum, StrEnum
from typing import Final


class PrivacyClass(IntEnum):
    STRICT = 1  # green: high protection
    MEDIUM = 2  # orange
    LOW = 3  # red: low protection


class Denial(StrEnum):
    """Why data may not go to a model; shown to users as error codes."""

    MODEL_UNCLASSIFIED = "model_unclassified"
    PRIVACY_CLASS = "privacy_class"


DEFAULT_DOCUMENT_CLASS: Final = PrivacyClass.STRICT


def parse(value: object) -> PrivacyClass | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    try:
        return PrivacyClass(value)
    except ValueError:
        return None


def effective(*classes: object) -> PrivacyClass:
    """The class combined data needs: the strictest of the sources; unknown counts as strict."""
    parsed = [parse(c) for c in classes]
    if not parsed or any(p is None for p in parsed):
        return PrivacyClass.STRICT
    return min(p for p in parsed if p is not None)


def decide(model_class: object, *data_classes: object) -> Denial | None:
    """``None`` if a model of ``model_class`` may receive data of all ``data_classes``."""
    model = parse(model_class)
    if model is None:
        return Denial.MODEL_UNCLASSIFIED
    return None if model <= effective(*data_classes) else Denial.PRIVACY_CLASS
