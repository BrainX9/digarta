"""Where each value of a revision came from (0.7.0, ADR-0018).

Provenance is stored per field with the revision (revisions are append-only, so it is written
once, together with the content). Keys are ``title``, ``created``, ``correspondent``,
``document_type``, ``archive_serial_number``, ``tags.<id>`` and ``custom_fields.<id>``; values
are ``{"source": <Origin>}`` plus ``"rules"`` (rule IDs) for rule values. Values only: no
document text, no keywords.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from digarta.rules.evaluate import Resolution

Provenance = dict[str, dict[str, object]]


class Origin(StrEnum):
    AI = "ai"
    RULE = "rule"
    AUTOMATION = "automation"
    MANUAL = "manual"
    CHAT = "chat"
    PAPERLESS = "paperless"  # taken over from the document in Paperless-ngx
    FILENAME = "filename"  # the title DIGARTA derived from the file name


_SCALARS: Final = ("title", "created", "correspondent", "document_type", "archive_serial_number")


def flatten(content: Mapping[str, object]) -> dict[str, object]:
    """The canonical content as one value per provenance key (empty values are left out)."""
    values: dict[str, object] = {}
    for key in _SCALARS:
        value = content.get(key)
        if value is not None and value != "":
            values[key] = value
    tags = content.get("tags")
    for tag in tags if isinstance(tags, list) else []:
        values[f"tags.{tag}"] = True
    fields = content.get("custom_fields")
    for item in fields if isinstance(fields, list) else []:
        if isinstance(item, dict) and "field" in item:
            values[f"custom_fields.{item['field']}"] = item.get("value")
    return values


def derive(
    previous: Mapping[str, object] | None,
    previous_provenance: Mapping[str, Mapping[str, object]] | None,
    current: Mapping[str, object],
    origin: Origin,
) -> Provenance:
    """Values that changed against ``previous`` (or are new) get ``origin``; unchanged values
    keep their earlier provenance."""
    before = flatten(previous) if previous is not None else {}
    earlier = previous_provenance or {}
    result: Provenance = {}
    for key, value in flatten(current).items():
        if key in before and before[key] == value and key in earlier:
            result[key] = dict(earlier[key])
        else:
            result[key] = {"source": origin.value}
    return result


def mark_rules(
    provenance: Provenance,
    resolution: Resolution,
    task_field: int | None,
    origin: Origin = Origin.RULE,
) -> Provenance:
    """Record the rules behind the values ``apply`` set."""
    marked = dict(provenance)
    for name, rules in resolution.sources.items():
        key = _key(name, task_field)
        if key is not None:
            marked[key] = {"source": origin.value, "rules": list(rules)}
    for tag, rules in resolution.tags.items():
        if f"tags.{tag}" not in provenance:  # a tag that was there already keeps its origin
            marked[f"tags.{tag}"] = {"source": origin.value, "rules": list(rules)}
    return marked


def _key(name: str, task_field: int | None) -> str | None:
    if name == "task":
        return f"custom_fields.{task_field}" if task_field is not None else None
    return name


def apply(
    content: Mapping[str, object], resolution: Resolution, task_field: int | None
) -> dict[str, object]:
    """``content`` (canonical) with the resolved values set and tags added."""
    result = dict(content)
    fields = result.get("custom_fields")
    values: dict[int, object] = (
        {int(str(f["field"])): f.get("value") for f in fields if isinstance(f, dict)}
        if isinstance(fields, list)
        else {}
    )
    for name, value in resolution.values.items():
        if name in {"correspondent", "document_type"}:
            result[name] = value
        elif name.startswith("custom_fields."):
            values[int(name.split(".", 1)[1])] = value
        elif name == "task" and task_field is not None:
            values[task_field] = value
    result["custom_fields"] = [{"field": k, "value": v} for k, v in sorted(values.items())]
    tags = result.get("tags")
    existing = [t for t in tags if isinstance(t, int)] if isinstance(tags, list) else []
    result["tags"] = sorted(set(existing) | set(resolution.tags))
    return result
