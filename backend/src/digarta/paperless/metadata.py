"""Reading correspondents, document types, tags and custom fields from Paperless-ngx (FR-40).

Paperless-ngx already filters these lists by the object permissions of the token's user, so a
cache filled with a connection's token holds exactly what that user may see (ADR-0011).

Responses are untrusted: only known fields are kept, each one validated, and invalid entries
are skipped. DIGARTA builds the page URLs itself and never follows ``next`` links, which
could point to another host.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, PaperlessErrorCode, clean_text, get_json

PAGE_SIZE: Final = 100
MAX_ITEMS_PER_KIND: Final = 10_000
MAX_NAME_LENGTH: Final = 128
MAX_SELECT_OPTIONS: Final = 500
MAX_OPTION_ID_LENGTH: Final = 64
_MAX_ID: Final = 2**63 - 1
_COLOR: Final = re.compile(r"^#[0-9a-fA-F]{6}$")
_CURRENCY: Final = re.compile(r"^[A-Z]{3}$")


class MetadataKind(StrEnum):
    CORRESPONDENT = "correspondent"
    DOCUMENT_TYPE = "document_type"
    TAG = "tag"
    CUSTOM_FIELD = "custom_field"


ENDPOINTS: Final = {
    MetadataKind.CORRESPONDENT: "correspondents/",
    MetadataKind.DOCUMENT_TYPE: "document_types/",
    MetadataKind.TAG: "tags/",
    MetadataKind.CUSTOM_FIELD: "custom_fields/",
}

# Data types of custom fields in Paperless-ngx 3.x; fields of other types are skipped.
CUSTOM_FIELD_TYPES: Final = frozenset(
    {
        "string",
        "url",
        "date",
        "boolean",
        "integer",
        "float",
        "monetary",
        "documentlink",
        "select",
        "longtext",
    }
)

type Details = dict[str, object]


@dataclass(frozen=True)
class MetadataItem:
    kind: MetadataKind
    paperless_id: int
    name: str
    details: Details = field(default_factory=dict)


@dataclass
class FetchResult:
    items: list[MetadataItem] = field(default_factory=list)
    skipped: int = 0
    truncated: bool = False
    denied: bool = False


def _id(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= _MAX_ID:
        return None
    return value


def _tag_details(raw: dict[str, object]) -> Details:
    color = raw.get("color")
    return {
        "color": color if isinstance(color, str) and _COLOR.fullmatch(color) else None,
        "is_inbox_tag": raw.get("is_inbox_tag") is True,
        "parent": _id(raw.get("parent")),
    }


def _select_options(extra: object) -> list[dict[str, str]]:
    options = extra.get("select_options") if isinstance(extra, dict) else None
    if not isinstance(options, list):
        return []
    cleaned: list[dict[str, str]] = []
    for option in options[:MAX_SELECT_OPTIONS]:
        if not isinstance(option, dict):
            continue
        option_id, label = option.get("id"), option.get("label")
        if not isinstance(option_id, str) or not isinstance(label, str):
            continue
        option_id = clean_text(option_id, MAX_OPTION_ID_LENGTH)
        label = clean_text(label, MAX_NAME_LENGTH)
        if option_id and label:
            cleaned.append({"id": option_id, "label": label})
    return cleaned


def _custom_field_details(raw: dict[str, object]) -> Details | None:
    data_type = raw.get("data_type")
    if data_type not in CUSTOM_FIELD_TYPES:
        return None
    details: Details = {"data_type": data_type}
    if data_type == "select":
        details["select_options"] = _select_options(raw.get("extra_data"))
    if data_type == "monetary":
        extra = raw.get("extra_data")
        currency = extra.get("default_currency") if isinstance(extra, dict) else None
        if isinstance(currency, str) and _CURRENCY.fullmatch(currency):
            details["default_currency"] = currency
    return details


_DETAILS: Final[dict[MetadataKind, Callable[[dict[str, object]], Details | None]]] = {
    MetadataKind.CORRESPONDENT: lambda raw: {},
    MetadataKind.DOCUMENT_TYPE: lambda raw: {},
    MetadataKind.TAG: _tag_details,
    MetadataKind.CUSTOM_FIELD: _custom_field_details,
}


def parse_item(kind: MetadataKind, raw: object) -> MetadataItem | None:
    """A validated entry, or ``None`` if ``raw`` is not usable."""
    if not isinstance(raw, dict):
        return None
    paperless_id = _id(raw.get("id"))
    name = raw.get("name")
    if paperless_id is None or not isinstance(name, str):
        return None
    name = clean_text(name, MAX_NAME_LENGTH)
    details = _DETAILS[kind](raw)
    if not name or details is None:
        return None
    return MetadataItem(kind=kind, paperless_id=paperless_id, name=name, details=details)


async def fetch_kind(
    client: OutboundClient, base_url: str, token: str, kind: MetadataKind
) -> FetchResult:
    """All entries of one kind the token may see, page by page, up to ``MAX_ITEMS_PER_KIND``."""
    result = FetchResult()
    seen: set[int] = set()
    received = 0  # entries actually returned: the server may use a smaller page size (#99)
    page = 1
    while True:
        params = {"page": page, "page_size": PAGE_SIZE}
        try:
            body, _ = await get_json(client, base_url, ENDPOINTS[kind], token, params)
        except PaperlessError as exc:
            if exc.code != PaperlessErrorCode.PERMISSION_DENIED:
                raise
            # The user may not see this kind at all: it stays empty for this connection.
            result.denied = True
            return result
        if not isinstance(body, dict):
            raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
        count, results = body.get("count"), body.get("results")
        if isinstance(count, bool) or not isinstance(count, int) or not isinstance(results, list):
            raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE)
        new_ids = 0
        for raw in results:
            item = parse_item(kind, raw)
            if item is None:
                result.skipped += 1
            elif item.paperless_id not in seen:
                new_ids += 1
                if len(result.items) >= MAX_ITEMS_PER_KIND:
                    result.truncated = True
                    return result
                seen.add(item.paperless_id)
                result.items.append(item)
        received += len(results)
        if not results or received >= count:
            return result
        if page > 1 and new_ids == 0 and len(results) > result.skipped:
            raise PaperlessError(PaperlessErrorCode.PAGINATION_IGNORED)
        if received >= MAX_ITEMS_PER_KIND:
            result.truncated = True
            return result
        page += 1


async def fetch_all(client: OutboundClient, base_url: str, token: str) -> FetchResult:
    """Every kind; raises ``PaperlessError`` if any list cannot be read."""
    combined = FetchResult()
    for kind in MetadataKind:
        part = await fetch_kind(client, base_url, token, kind)
        combined.items.extend(part.items)
        combined.skipped += part.skipped
        combined.truncated = combined.truncated or part.truncated
        combined.denied = combined.denied or part.denied
    return combined
