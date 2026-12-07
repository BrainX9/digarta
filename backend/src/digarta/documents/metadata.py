"""Metadata of a revision and its validation against the user's Paperless-ngx cache (#28).

The content mirrors what Paperless-ngx ``post_document`` accepts (title, created, correspondent,
document type, tags, archive serial number and custom field values as a mapping of field ID to
value). Every ID must be known from the metadata cache of the user's own connection to the
chosen instance (AGENTS.md §7); values of custom fields are checked per data type.
"""

import math
import re
import unicodedata
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Annotated, Final
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

from digarta.paperless.metadata import MetadataKind

MAX_TITLE_LENGTH: Final = 128
MAX_TAGS: Final = 100
MAX_CUSTOM_FIELDS: Final = 50
MAX_TEXT_LENGTH: Final = 128
MAX_LONG_TEXT_LENGTH: Final = 10_000
MAX_URL_LENGTH: Final = 200
MAX_DOCUMENT_LINKS: Final = 20
ASN_MAX: Final = 0xFFFFFFFF
INT_MIN, INT_MAX = -(2**31), 2**31 - 1
_ISO_DATE: Final = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONETARY: Final = re.compile(r"^(?:[A-Z]{3})?-?\d{1,12}(?:\.\d{1,2})?$")

PaperlessId = Annotated[int, Field(ge=1, le=2**63 - 1, strict=True)]


class CustomFieldValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    field: PaperlessId
    value: JsonValue = None


class RevisionContent(BaseModel):
    """What the user wants Paperless-ngx to store; validated again before every use."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    instance_id: uuid.UUID
    title: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TITLE_LENGTH)]
    created: date | None = None
    correspondent: PaperlessId | None = None
    document_type: PaperlessId | None = None
    tags: Annotated[list[PaperlessId], Field(max_length=MAX_TAGS)] = []
    archive_serial_number: Annotated[int, Field(ge=0, le=ASN_MAX, strict=True)] | None = None
    custom_fields: Annotated[list[CustomFieldValue], Field(max_length=MAX_CUSTOM_FIELDS)] = []

    def canonical(self) -> dict[str, object]:
        """Normalised form for storage and comparison (sorted, cleaned)."""
        data = self.model_dump(mode="json")
        data["title"] = clean(self.title, MAX_TITLE_LENGTH)
        data["tags"] = sorted(set(self.tags))
        data["custom_fields"] = sorted(
            ({"field": f.field, "value": f.value} for f in self.custom_fields),
            key=lambda item: int(str(item["field"])),
        )
        return data


def clean(value: str, max_length: int, *, keep_newlines: bool = False) -> str:
    """Remove control and format characters (except newlines and tabs if asked) and trim."""
    allowed = {"\n", "\t"} if keep_newlines else set()
    kept = "".join(c for c in value if c in allowed or unicodedata.category(c)[0] != "C")
    return kept.strip()[:max_length]


@dataclass(frozen=True)
class FieldError:
    field: str
    code: str


@dataclass
class KnownMetadata:
    """The IDs a user's connection may use, from the metadata cache (#27)."""

    ids: dict[MetadataKind, set[int]] = field(default_factory=dict)
    custom_field_types: dict[int, str] = field(default_factory=dict)
    select_options: dict[int, set[str]] = field(default_factory=dict)

    @classmethod
    def from_items(cls, items: Iterable[tuple[str, int, dict[str, object]]]) -> KnownMetadata:
        known = cls(ids={kind: set() for kind in MetadataKind})
        for kind, paperless_id, details in items:
            metadata_kind = MetadataKind(kind)
            known.ids[metadata_kind].add(paperless_id)
            if metadata_kind is MetadataKind.CUSTOM_FIELD:
                known.custom_field_types[paperless_id] = str(details.get("data_type"))
                options = details.get("select_options")
                if isinstance(options, list):
                    known.select_options[paperless_id] = {
                        str(option["id"]) for option in options if isinstance(option, dict)
                    }
        return known


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_value(data_type: str, value: object, options: set[str]) -> str | None:
    """An error code, or ``None`` if ``value`` fits ``data_type`` (``None`` always fits)."""
    if value is None:
        return None
    match data_type:
        case "string" | "longtext":
            long = data_type == "longtext"
            limit = MAX_LONG_TEXT_LENGTH if long else MAX_TEXT_LENGTH
            if (
                not isinstance(value, str)
                or len(value) > limit
                or clean(value, limit, keep_newlines=long) != value.strip()
            ):
                return "invalid_text"
        case "url":
            if not isinstance(value, str) or len(value) > MAX_URL_LENGTH:
                return "invalid_url"
            parts = urlsplit(value)
            if parts.scheme not in {"http", "https"} or not parts.netloc:
                return "invalid_url"
        case "date":
            if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
                return "invalid_date"
            try:
                date.fromisoformat(value)
            except ValueError:
                return "invalid_date"
        case "boolean":
            if not isinstance(value, bool):
                return "invalid_boolean"
        case "integer":
            if not _is_int(value) or not INT_MIN <= value <= INT_MAX:  # type: ignore[operator]
                return "invalid_integer"
        case "float":
            if not (_is_int(value) or isinstance(value, float)) or not math.isfinite(value):  # type: ignore[arg-type]
                return "invalid_number"
        case "monetary":
            if not isinstance(value, str) or not _MONETARY.fullmatch(value):
                return "invalid_amount"
        case "select":
            if not isinstance(value, str) or value not in options:
                return "unknown_option"
        case "documentlink":
            if (
                not isinstance(value, list)
                or len(value) > MAX_DOCUMENT_LINKS
                or not all(_is_int(v) and v > 0 for v in value)
                or len(set(value)) != len(value)
            ):
                return "invalid_document_links"
        case _:
            return "unsupported_field_type"
    return None


def check_value(data_type: str, value: object, options: set[str]) -> str | None:
    """Public form of the per-type check, for rule consequences (0.7.0)."""
    return _check_value(data_type, value, options)


def validate(content: RevisionContent, known: KnownMetadata) -> list[FieldError]:
    """Field errors of ``content`` against the IDs and field types the user may use."""
    errors: list[FieldError] = []
    if not clean(content.title, MAX_TITLE_LENGTH):
        errors.append(FieldError("title", "required"))
    references: Sequence[tuple[str, int | None, MetadataKind]] = (
        ("correspondent", content.correspondent, MetadataKind.CORRESPONDENT),
        ("document_type", content.document_type, MetadataKind.DOCUMENT_TYPE),
    )
    for name, value, kind in references:
        if value is not None and value not in known.ids.get(kind, set()):
            errors.append(FieldError(name, f"unknown_{name}"))
    if len(set(content.tags)) != len(content.tags):
        errors.append(FieldError("tags", "duplicate"))
    for index, tag in enumerate(content.tags):
        if tag not in known.ids.get(MetadataKind.TAG, set()):
            errors.append(FieldError(f"tags[{index}]", "unknown_tag"))
    seen: set[int] = set()
    for index, item in enumerate(content.custom_fields):
        path = f"custom_fields[{index}]"
        if item.field in seen:
            errors.append(FieldError(path, "duplicate"))
            continue
        seen.add(item.field)
        data_type = known.custom_field_types.get(item.field)
        if data_type is None:
            errors.append(FieldError(path, "unknown_custom_field"))
            continue
        code = _check_value(data_type, item.value, known.select_options.get(item.field, set()))
        if code is not None:
            errors.append(FieldError(f"{path}.value", code))
    return errors
