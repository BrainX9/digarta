"""Typed rule conditions and consequences (0.7.0, ADR-0018).

Rules are structured data, never code: every condition and consequence is one of the kinds
below, validated with Pydantic (unknown kinds or extra keys are refused). Keywords are plain
substrings compared without case; there are no regular expressions and nothing is executed.
References are Paperless-ngx IDs of one instance; whether they still exist is checked on every
use (``rules.validate``), not here.
"""

import hashlib
import json
import re
import unicodedata
import uuid
from collections.abc import Sequence
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, JsonValue, model_validator

from digarta.documents.metadata import PaperlessId, clean

MAX_CONDITIONS: Final = 10
MAX_CONSEQUENCES: Final = 20
MAX_TAGS_PER_RULE: Final = 20
MIN_KEYWORD_LENGTH: Final = 2
MAX_KEYWORD_LENGTH: Final = 100
MAX_SENDER_LENGTH: Final = 254
_SENDER: Final = re.compile(r"^(?:[^@\s<>]+@|@)[a-z0-9.-]+\.[a-z]{2,63}$")


def normalise(text: str) -> str:
    """How keywords and the text they are looked for in are compared: case, width and
    spacing do not matter (NFKC, casefold, single spaces)."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(folded.split())


def _keyword(value: str) -> str:
    cleaned = " ".join(clean(value, MAX_KEYWORD_LENGTH).split())
    if len(cleaned) < MIN_KEYWORD_LENGTH:
        raise ValueError("keyword_too_short")
    return cleaned


def _sender(value: str) -> str:
    """An address (``name@example.org``) or a domain (``@example.org``), lower case."""
    cleaned = clean(value, MAX_SENDER_LENGTH).lower()
    if not _SENDER.fullmatch(cleaned):
        raise ValueError("invalid_sender")
    return cleaned


Keyword = Annotated[str, Field(max_length=MAX_KEYWORD_LENGTH), AfterValidator(_keyword)]
Sender = Annotated[str, Field(max_length=MAX_SENDER_LENGTH), AfterValidator(_sender)]

_STRICT = ConfigDict(extra="forbid", frozen=True)


class CorrespondentIs(BaseModel):
    model_config = _STRICT
    kind: Literal["correspondent"]
    id: PaperlessId


class DocumentTypeIs(BaseModel):
    model_config = _STRICT
    kind: Literal["document_type"]
    id: PaperlessId


class TitleContains(BaseModel):
    """The title or, before a title exists, the file name contains the keyword."""

    model_config = _STRICT
    kind: Literal["title_contains"]
    text: Keyword


class TextContains(BaseModel):
    model_config = _STRICT
    kind: Literal["text_contains"]
    text: Keyword


class SenderIs(BaseModel):
    """E-mail sender (the ``From`` address of an e-mail or of the e-mail an attachment came
    with): a full address or ``@domain``."""

    model_config = _STRICT
    kind: Literal["sender"]
    value: Sender


Condition = Annotated[
    CorrespondentIs | DocumentTypeIs | TitleContains | TextContains | SenderIs,
    Field(discriminator="kind"),
]


# Conditions on how a document arrived (automation rules only, 0.7.0, ADR-0019). They come from
# the authenticated upload, never from the document or anything a client claims.
class SourceIs(BaseModel):
    model_config = _STRICT
    kind: Literal["source"]
    value: Literal["web", "api"]


class ApiKeyIs(BaseModel):
    """The upload was authenticated with this API key of the rule's owner (internal ID)."""

    model_config = _STRICT
    kind: Literal["api_key"]
    id: uuid.UUID


class FileKindIs(BaseModel):
    model_config = _STRICT
    kind: Literal["file_kind"]
    value: Literal["pdf", "eml"]


class MissingTextLayer(BaseModel):
    """At least one page has no text layer of its own (0.8.0): Tesseract had to recognise it."""

    model_config = _STRICT
    kind: Literal["missing_text"]


AutomationCondition = Annotated[
    TitleContains | TextContains | SenderIs | SourceIs | ApiKeyIs | FileKindIs | MissingTextLayer,
    Field(discriminator="kind"),
]
INTAKE_KINDS: Final = frozenset({"source", "api_key", "file_kind"})


class SetCorrespondent(BaseModel):
    model_config = _STRICT
    kind: Literal["set_correspondent"]
    id: PaperlessId


class SetDocumentType(BaseModel):
    model_config = _STRICT
    kind: Literal["set_document_type"]
    id: PaperlessId


class AddTags(BaseModel):
    model_config = _STRICT
    kind: Literal["add_tags"]
    ids: Annotated[list[PaperlessId], Field(min_length=1, max_length=MAX_TAGS_PER_RULE)]


class SetCustomField(BaseModel):
    """The value is checked against the field's data type when the rule is used."""

    model_config = _STRICT
    kind: Literal["set_custom_field"]
    field: PaperlessId
    value: JsonValue


class SetTask(BaseModel):
    """Mark (true) or unmark (false) the document as a task via the instance's task field."""

    model_config = _STRICT
    kind: Literal["set_task"]
    value: Annotated[bool, Field(strict=True)]


Consequence = Annotated[
    SetCorrespondent | SetDocumentType | AddTags | SetCustomField | SetTask,
    Field(discriminator="kind"),
]


def target(consequence: Consequence) -> str:
    """The field a consequence writes; two consequences of one rule never share one."""
    match consequence:
        case SetCorrespondent():
            return "correspondent"
        case SetDocumentType():
            return "document_type"
        case AddTags():
            return "tags"
        case SetCustomField(field=field_id):
            return f"custom_fields.{field_id}"
        case SetTask():
            return "task"


class RuleBody(BaseModel):
    """Conditions (all must hold) and consequences of one rule."""

    model_config = _STRICT

    conditions: Annotated[list[Condition], Field(min_length=1, max_length=MAX_CONDITIONS)]
    consequences: Annotated[list[Consequence], Field(min_length=1, max_length=MAX_CONSEQUENCES)]

    @model_validator(mode="after")
    def _unique(self) -> RuleBody:
        targets = [target(c) for c in self.consequences]
        if len(set(targets)) != len(targets):
            raise ValueError("duplicate_consequence")
        keys = [_condition_key(c) for c in self.conditions]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate_condition")
        for single in ("correspondent", "document_type", "sender"):  # AND of two never holds
            if sum(1 for c in self.conditions if c.kind == single) > 1:
                raise ValueError("duplicate_condition")
        return self


def _condition_key(condition: Condition | AutomationCondition) -> str:
    return json.dumps(condition.model_dump(mode="json"), sort_keys=True)


def fingerprint(conditions: Sequence[Condition]) -> str:
    """Identical conditions (in any order, any case) give the same fingerprint: confirming the
    same rule twice must not create a second one."""
    keys = sorted(
        json.dumps(
            {
                k: normalise(v) if isinstance(v, str) else v
                for k, v in c.model_dump(mode="json").items()
            },
            sort_keys=True,
        )
        for c in conditions
    )
    return hashlib.sha256("\n".join(keys).encode()).hexdigest()
