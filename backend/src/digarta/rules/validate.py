"""Are a rule's references still valid? (0.7.0, ADR-0018)

Paperless-ngx metadata can be deleted or changed after a rule was saved. Before every use a
rule is checked against the user's current metadata cache; a rule with any problem is not
applied at all (decided by the PO) and is shown as stale with the reasons. Nothing is ever
created again because of a rule.
"""

from collections.abc import Sequence

from digarta.documents.metadata import KnownMetadata, check_value
from digarta.paperless.metadata import MetadataKind
from digarta.rules.model import (
    AddTags,
    Consequence,
    CorrespondentIs,
    DocumentTypeIs,
    RuleBody,
    SetCorrespondent,
    SetCustomField,
    SetDocumentType,
    SetTask,
)


def problems(body: RuleBody, known: KnownMetadata, task_field: int | None) -> list[str]:
    """Reasons like ``unknown_tag:7``; empty if the rule can be used as it is."""
    found: list[str] = []

    def need(kind: MetadataKind, value: int, code: str) -> None:
        if value not in known.ids.get(kind, set()):
            found.append(f"{code}:{value}")

    for condition in body.conditions:
        match condition:
            case CorrespondentIs(id=value):
                need(MetadataKind.CORRESPONDENT, value, "unknown_correspondent")
            case DocumentTypeIs(id=value):
                need(MetadataKind.DOCUMENT_TYPE, value, "unknown_document_type")
            case _:
                pass
    found.extend(consequence_problems(body.consequences, known, task_field))
    return found


def consequence_problems(
    consequences: Sequence[Consequence], known: KnownMetadata, task_field: int | None
) -> list[str]:
    """Reasons why consequences cannot be applied with the user's current metadata."""
    found: list[str] = []

    def need(kind: MetadataKind, value: int, code: str) -> None:
        if value not in known.ids.get(kind, set()):
            found.append(f"{code}:{value}")

    for consequence in consequences:
        match consequence:
            case SetCorrespondent(id=value):
                need(MetadataKind.CORRESPONDENT, value, "unknown_correspondent")
            case SetDocumentType(id=value):
                need(MetadataKind.DOCUMENT_TYPE, value, "unknown_document_type")
            case AddTags(ids=ids):
                for tag in ids:
                    need(MetadataKind.TAG, tag, "unknown_tag")
            case SetCustomField(field=field_id, value=field_value):
                data_type = known.custom_field_types.get(field_id)
                if data_type is None:
                    found.append(f"unknown_custom_field:{field_id}")
                elif field_value is None:
                    found.append(f"empty_value:{field_id}")
                else:
                    options = known.select_options.get(field_id, set())
                    code = check_value(data_type, field_value, options)
                    if code is not None:
                        found.append(f"{code}:{field_id}")
            case SetTask():
                if task_field is None:
                    found.append("no_task_field")
                elif known.custom_field_types.get(task_field) != "boolean":
                    found.append(f"unknown_custom_field:{task_field}")
    return found
