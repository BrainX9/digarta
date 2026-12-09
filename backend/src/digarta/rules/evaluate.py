"""Deterministic rule evaluation (0.7.0, ADR-0018): no database, no network, no AI.

``resolve`` finds the rules whose conditions all hold and combines their consequences:

- tags of all matching rules are united;
- for every other field, rules that agree on the value combine; if they disagree, the rule
  with more conditions (the more specific one) wins; if the most specific rules still disagree,
  no value is set and the field is reported as a conflict for the user to decide.

Document text is only ever searched for the keywords of the user's own rules; nothing in the
text can change which rules exist or what they do.
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

from digarta.rules.model import (
    AddTags,
    ApiKeyIs,
    AutomationCondition,
    Condition,
    Consequence,
    CorrespondentIs,
    DocumentTypeIs,
    FileKindIs,
    MissingTextLayer,
    RuleBody,
    SenderIs,
    SetCorrespondent,
    SetCustomField,
    SetDocumentType,
    SetTask,
    SourceIs,
    TextContains,
    TitleContains,
    normalise,
    target,
)

# Only the beginning of long documents is searched (bounded work per document).
MAX_TEXT_CHARS: Final = 200_000
_FROM_LINE: Final = re.compile(r"^\s*from:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_ADDRESS: Final = re.compile(r"[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,63}", re.IGNORECASE)


def sender_of(first_page: str | None) -> str | None:
    """The address in the first ``From:`` line of an e-mail's text (DIGARTA renders the mail
    headers at the top of the body), lower case; ``None`` if there is none."""
    if not first_page:
        return None
    line = _FROM_LINE.search(first_page[:4000])
    if line is None:
        return None
    address = _ADDRESS.search(line.group(1))
    return address.group(0).lower() if address else None


@dataclass(frozen=True)
class Facts:
    """What conditions are checked against, normalised once per document."""

    title: str = ""
    text: str = ""
    sender: str | None = None
    correspondent: int | None = None
    document_type: int | None = None
    # How the document arrived (automation rules, ADR-0019); from the authenticated upload.
    source: str | None = None
    api_key_id: uuid.UUID | None = None
    file_kind: str | None = None
    has_text: bool = False  # False at upload: content conditions cannot be decided yet
    missing_text: bool = False  # some page had no text layer of its own (0.8.0)

    @classmethod
    def of(
        cls,
        *,
        title: str,
        pages: Iterable[str] = (),
        sender: str | None = None,
        correspondent: int | None = None,
        document_type: int | None = None,
        source: str | None = None,
        api_key_id: uuid.UUID | None = None,
        file_kind: str | None = None,
        missing_text: bool = False,
    ) -> Facts:
        pages = list(pages)
        text = "\n".join(pages)[:MAX_TEXT_CHARS]
        return cls(
            title=normalise(title),
            text=normalise(text),
            sender=sender.lower() if sender else None,
            correspondent=correspondent,
            document_type=document_type,
            source=source,
            api_key_id=api_key_id,
            file_kind=file_kind,
            has_text=bool(pages),
            missing_text=missing_text,
        )


def holds(condition: Condition | AutomationCondition, facts: Facts) -> bool:
    match condition:
        case SourceIs(value=value):
            return facts.source == value
        case ApiKeyIs(id=value):
            return facts.api_key_id is not None and facts.api_key_id == value
        case FileKindIs(value=value):
            return facts.file_kind == value
        case MissingTextLayer():
            return facts.missing_text
        case CorrespondentIs(id=value):
            return facts.correspondent == value
        case DocumentTypeIs(id=value):
            return facts.document_type == value
        case TitleContains(text=keyword):
            return normalise(keyword) in facts.title
        case TextContains(text=keyword):
            return normalise(keyword) in facts.text
        case SenderIs(value=sender):
            if facts.sender is None:
                return False
            if sender.startswith("@"):
                return facts.sender.endswith(sender)
            return facts.sender == sender


def matches(body: RuleBody, facts: Facts) -> bool:
    return all(holds(c, facts) for c in body.conditions)


@dataclass(frozen=True)
class Rule:
    """A rule as the evaluator sees it: an ID for provenance and its body."""

    id: str
    body: RuleBody

    @property
    def specificity(self) -> int:
        return len(self.body.conditions)


@dataclass
class Resolution:
    """What matching rules set: ``values`` by field (``correspondent``, ``document_type``,
    ``custom_fields.<id>``, ``task``), the rules behind each value, tags with their rules,
    and conflicts (field -> the rules that disagree)."""

    matched: list[str] = field(default_factory=list)
    values: dict[str, object] = field(default_factory=dict)
    sources: dict[str, list[str]] = field(default_factory=dict)
    tags: dict[int, list[str]] = field(default_factory=dict)
    conflicts: dict[str, list[str]] = field(default_factory=dict)

    @property
    def applied(self) -> list[str]:
        """Rules that contributed at least one value or tag."""
        used = {rule for rules in self.sources.values() for rule in rules}
        used |= {rule for rules in self.tags.values() for rule in rules}
        return [rule for rule in self.matched if rule in used]


def _value(consequence: Consequence) -> object:
    match consequence:
        case SetCorrespondent(id=value) | SetDocumentType(id=value):
            return value
        case SetCustomField(value=value) | SetTask(value=value):
            return value
        case AddTags():  # pragma: no cover - tags are handled separately
            return None


def resolve(rules: Sequence[Rule], facts: Facts) -> Resolution:
    result = Resolution()
    candidates: dict[str, list[tuple[Rule, object]]] = defaultdict(list)
    for rule in rules:
        if not matches(rule.body, facts):
            continue
        result.matched.append(rule.id)
        for consequence in rule.body.consequences:
            if isinstance(consequence, AddTags):
                for tag in consequence.ids:
                    result.tags.setdefault(tag, []).append(rule.id)
            else:
                candidates[target(consequence)].append((rule, _value(consequence)))
    for name, options in candidates.items():
        best = max(rule.specificity for rule, _ in options)
        top = [(rule, value) for rule, value in options if rule.specificity == best]
        values = {_key(value) for _, value in top}
        if len(values) == 1:
            chosen = top[0][1]
            result.values[name] = chosen
            # Every matching rule that wanted this value counts as a source.
            result.sources[name] = [r.id for r, v in options if _key(v) == _key(chosen)]
        else:
            result.conflicts[name] = [rule.id for rule, _ in top]
    return result


def _key(value: object) -> str:
    return repr(value)
