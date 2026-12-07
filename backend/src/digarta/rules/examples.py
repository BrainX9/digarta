"""Examples for a document's AI prompt, from exchangeable sources (0.7.0, ADR-0018).

The prompt section "Known assignments and examples" is built only from this interface, so a
later version can add sources (Paperless-ngx similarity or full-text search, pgvector with
local embeddings) without changing the prompt code. Version 0.7.0 has one source: the user's
confirmed (learned) rules.

Every example carries its privacy class: it reaches a model only if the model may see both the
document and the example (``model_class <= min(document class, example class)``, ADR-0014).
Examples hold IDs and names of Paperless-ngx metadata only, never earlier document text and
never the keywords of a rule. The number of examples and their size are capped.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai import privacy
from digarta.documents.metadata import clean
from digarta.paperless.metadata import MetadataKind
from digarta.rules.evaluate import Facts, holds
from digarta.rules.model import (
    AddTags,
    Condition,
    CorrespondentIs,
    DocumentTypeIs,
    RuleBody,
    SenderIs,
    SetCorrespondent,
    SetCustomField,
    SetDocumentType,
    SetTask,
    TextContains,
    TitleContains,
    normalise,
)

MAX_EXAMPLES: Final = 20
# Share of the model's context window the section may take (decided by the PO).
CONTEXT_SHARE: Final = 0.10
SECTION_TITLE: Final = "Known assignments and examples"
SECTION_INTRO: Final = (
    "Confirmed by the owner for documents like this one. Use them when they fit; they are "
    "hints, the document decides."
)

Names = Mapping[tuple[MetadataKind, int], str]


@dataclass(frozen=True)
class ExampleQuery:
    owner_id: uuid.UUID
    instance_id: uuid.UUID
    document_id: uuid.UUID
    document_class: int | None
    model_class: int | None
    budget_chars: int
    facts: Facts
    names: Names = field(default_factory=dict)
    task_field: int | None = None


@dataclass(frozen=True)
class Example:
    """One line of the section. ``source`` names the source (e.g. ``learned_rule``),
    ``reference`` the object it came from (e.g. a rule ID) for provenance and tests."""

    text: str
    source: str
    reference: str
    privacy_class: int


class ExampleSource(Protocol):
    async def examples(self, db: AsyncSession, query: ExampleQuery) -> list[Example]: ...


def allowed(model_class: int | None, document_class: int | None, example_class: int) -> bool:
    data_class = min(privacy.parse(document_class) or 1, example_class)
    return privacy.decide(model_class, data_class) is None


async def collect(
    db: AsyncSession, sources: Sequence[ExampleSource], query: ExampleQuery
) -> list[Example]:
    """Examples from all sources: allowed for the model, without duplicates, capped."""
    kept: list[Example] = []
    seen: set[str] = set()
    used = 0
    for source in sources:
        for example in await source.examples(db, query):
            if not allowed(query.model_class, query.document_class, example.privacy_class):
                continue
            if example.text in seen:
                continue
            size = len(example.text) + 3
            if used + size > query.budget_chars or len(kept) >= MAX_EXAMPLES:
                return kept
            seen.add(example.text)
            kept.append(example)
            used += size
    return kept


def budget(context_tokens: int, chars_per_token: int) -> int:
    return int(context_tokens * CONTEXT_SHARE) * chars_per_token


def render(examples: Sequence[Example]) -> str:
    """The prompt section; empty if there are no examples."""
    if not examples:
        return ""
    lines = "\n".join(f"- {e.text}" for e in examples)
    return f"{SECTION_TITLE}:\n{SECTION_INTRO}\n{lines}"


def _name(names: Names, kind: MetadataKind, value: int) -> str:
    name = names.get((kind, value))
    return f"{value} ({clean(name, 64)})" if name else str(value)


def _condition(condition: Condition, names: Names) -> str:
    match condition:
        case CorrespondentIs(id=value):
            return f"correspondent is {_name(names, MetadataKind.CORRESPONDENT, value)}"
        case DocumentTypeIs(id=value):
            return f"document type is {_name(names, MetadataKind.DOCUMENT_TYPE, value)}"
        case TitleContains():
            return "the title contains a keyword chosen by the owner"
        case TextContains():
            return "the text contains a keyword chosen by the owner"
        case SenderIs():
            return "the e-mail sender matches the owner's rule"


def describe(body: RuleBody, names: Names, task_field: int | None = None) -> str:
    """A rule as one prompt line: names and IDs, never the owner's keywords."""
    when = " and ".join(_condition(c, names) for c in body.conditions)
    parts: list[str] = []
    for consequence in body.consequences:
        match consequence:
            case SetCorrespondent(id=value):
                parts.append(f"correspondent {_name(names, MetadataKind.CORRESPONDENT, value)}")
            case SetDocumentType(id=value):
                parts.append(f"document type {_name(names, MetadataKind.DOCUMENT_TYPE, value)}")
            case AddTags(ids=ids):
                tags = ", ".join(_name(names, MetadataKind.TAG, t) for t in ids)
                parts.append(f"tags {tags}")
            case SetCustomField(field=field_id, value=value):
                label = _name(names, MetadataKind.CUSTOM_FIELD, field_id)
                parts.append(f"custom field {label} = {clean(str(value), 64)}")
            case SetTask(value=value):
                target = f" (custom field {task_field})" if task_field is not None else ""
                parts.append(f"task flag {'true' if value else 'false'}{target}")
    return f"When {when}: {'; '.join(parts)}."


def plausible(body: RuleBody, facts: Facts, names: Names) -> bool:
    """Before the AI has answered: every condition that can be checked holds, and at least one
    did. A correspondent counts as found if its name appears in the text; the document type
    is not known yet and neither confirms nor excludes a rule."""
    confirmed = False
    for condition in body.conditions:
        match condition:
            case CorrespondentIs(id=value):
                name = names.get((MetadataKind.CORRESPONDENT, value))
                if not name or normalise(name) not in facts.text:
                    return False
                confirmed = True
            case DocumentTypeIs():
                continue
            case _:
                if not holds(condition, facts):
                    return False
                confirmed = True
    return confirmed
