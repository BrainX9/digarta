"""Automation rules: model and plan (0.7.0, ADR-0019). No database, no network.

An automation rule is configured on purpose by its owner. Its conditions are about how a
document arrived (web or API, which of the owner's API keys, PDF or e-mail) and, once the text
is known, about its content. Its actions come from a fixed list; there are no scripts, no
network calls and nothing a document or an AI answer could add.

``plan`` combines all matching rules in the owner's order:

- privacy class: the strictest (lowest number) of all matching rules; lowering the protection
  below the document's class needs the admin's "automation allowed" for the owner;
- metadata: tags united, other fields from the first rule that sets them;
- instance, suggestion and model: from the first rule that sets them;
- automatic approval and automatic export: separate switches, each only with the permission.

The sensitive actions (lowering the class, automatic AI, automatic approval, automatic
export) are dropped from the plan, with a reason, when the owner lacks the permission; they are
checked again whenever the plan is executed.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from digarta.documents.metadata import PaperlessId, clean
from digarta.rules.evaluate import Facts, holds
from digarta.rules.model import (
    INTAKE_KINDS,
    MAX_CONDITIONS,
    MAX_CONSEQUENCES,
    AddTags,
    AutomationCondition,
    Consequence,
    _condition_key,
    target,
)

MAX_AUTOMATIONS: Final = 50
MAX_NAME_LENGTH: Final = 100
_STRICT = ConfigDict(extra="forbid", frozen=True)


class SuggestAction(BaseModel):
    """``ai``: ask the chosen model (privacy checks apply); ``rules``: learned rules only."""

    model_config = _STRICT
    mode: Literal["none", "ai", "rules"] = "none"
    model_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _model(self) -> SuggestAction:
        if (self.mode == "ai") != (self.model_id is not None):
            raise ValueError("model_required_for_ai")
        return self


class OcrAction(BaseModel):
    """Recognise the text with an OCR model (0.8.0, ADR-0023) before the suggestion:
    ``missing``: only pages without a text layer; ``all``: every page."""

    model_config = _STRICT
    model_id: uuid.UUID
    scope: Literal["missing", "all"] = "missing"


class ApproveAction(BaseModel):
    """Approve the suggestion automatically (strict criteria, ADR-0019), optionally only for
    these document types."""

    model_config = _STRICT
    enabled: bool = False
    document_types: Annotated[list[PaperlessId], Field(max_length=50)] = []


class Actions(BaseModel):
    model_config = _STRICT

    privacy_class: Annotated[int, Field(ge=1, le=3, strict=True)] | None = None
    instance_id: uuid.UUID | None = None
    consequences: Annotated[list[Consequence], Field(max_length=MAX_CONSEQUENCES)] = []
    ocr: OcrAction | None = None
    suggest: SuggestAction = SuggestAction()
    auto_approve: ApproveAction = ApproveAction()
    auto_export: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Actions:
        targets = [target(c) for c in self.consequences]
        if len(set(targets)) != len(targets):
            raise ValueError("duplicate_consequence")
        if (self.consequences or self.auto_approve.document_types) and self.instance_id is None:
            raise ValueError("instance_required")
        if self.auto_approve.enabled and self.suggest.mode == "none":
            raise ValueError("approve_needs_suggestion")
        if (
            self.privacy_class is None
            and self.instance_id is None
            and not self.consequences
            and self.ocr is None
            and self.suggest.mode == "none"
            and not self.auto_approve.enabled
            and not self.auto_export
        ):
            raise ValueError("no_action")
        return self


def _name(value: str) -> str:
    cleaned = " ".join(clean(value, MAX_NAME_LENGTH).split())
    if not cleaned:
        raise ValueError("name_required")
    return cleaned


class AutomationBody(BaseModel):
    model_config = _STRICT

    name: Annotated[str, Field(max_length=MAX_NAME_LENGTH), AfterValidator(_name)]
    conditions: Annotated[list[AutomationCondition], Field(min_length=1, max_length=MAX_CONDITIONS)]
    actions: Actions

    @model_validator(mode="after")
    def _check(self) -> AutomationBody:
        keys = [_condition_key(c) for c in self.conditions]
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate_condition")
        for single in ("source", "api_key", "file_kind", "sender"):
            if sum(1 for c in self.conditions if c.kind == single) > 1:
                raise ValueError("duplicate_condition")
        return self

    @property
    def intake_only(self) -> bool:
        """All conditions can be decided at upload, before the text is known."""
        return all(c.kind in INTAKE_KINDS for c in self.conditions)


class Sensitive:
    LOWER_CLASS = "lower_class"
    AI = "ai"
    OCR = "ocr"  # page images may leave DIGARTA (0.8.0)
    APPROVE = "approve"
    EXPORT = "export"


def sensitive(actions: Actions, base_class: int) -> list[str]:
    """Actions that need the admin's "automation allowed" for the owner."""
    found = []
    if actions.privacy_class is not None and actions.privacy_class > base_class:
        found.append(Sensitive.LOWER_CLASS)
    if actions.suggest.mode == "ai":
        found.append(Sensitive.AI)
    if actions.ocr is not None:
        found.append(Sensitive.OCR)
    if actions.auto_approve.enabled:
        found.append(Sensitive.APPROVE)
    if actions.auto_export:
        found.append(Sensitive.EXPORT)
    return found


@dataclass(frozen=True)
class Automation:
    """A rule as the planner sees it, in the owner's order."""

    id: str
    version: int
    body: AutomationBody


@dataclass
class Plan:
    """What the matching automations want for one document."""

    matched: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)  # need the text before they can decide
    privacy_class: int | None = None
    privacy_rules: list[str] = field(default_factory=list)
    instance_id: uuid.UUID | None = None
    consequences: list[Consequence] = field(default_factory=list)
    sources: dict[str, list[str]] = field(default_factory=dict)  # field -> automation IDs
    tags: dict[int, list[str]] = field(default_factory=dict)
    ocr: OcrAction | None = None
    ocr_rule: str | None = None
    suggest: SuggestAction = field(default_factory=SuggestAction)
    suggest_rule: str | None = None
    auto_approve: ApproveAction = field(default_factory=ApproveAction)
    approve_rule: str | None = None
    auto_export: bool = False
    export_rule: str | None = None
    blocked: list[dict[str, str]] = field(default_factory=list)  # {"rule", "action", "reason"}


def _decidable(condition: AutomationCondition, facts: Facts) -> bool:
    return condition.kind in INTAKE_KINDS or facts.has_text


def plan(
    automations: Sequence[Automation], facts: Facts, *, base_class: int, allowed: bool
) -> Plan:
    """Combine the matching automations (see module docstring). ``base_class`` is the
    document's class without automations (the admin's default at upload)."""
    result = Plan()
    for rule in automations:
        conditions = rule.body.conditions
        if not all(_decidable(c, facts) for c in conditions):
            if all(holds(c, facts) for c in conditions if c.kind in INTAKE_KINDS):
                result.pending.append(rule.id)
            continue
        if not all(holds(c, facts) for c in conditions):
            continue
        result.matched.append(rule.id)
        actions = rule.body.actions

        wanted = actions.privacy_class
        if wanted is not None:
            if wanted > base_class and not allowed:
                result.blocked.append(
                    {"rule": rule.id, "action": Sensitive.LOWER_CLASS, "reason": "not_allowed"}
                )
            elif result.privacy_class is None or wanted < result.privacy_class:
                result.privacy_class, result.privacy_rules = wanted, [rule.id]
            elif wanted == result.privacy_class:
                result.privacy_rules.append(rule.id)

        if actions.instance_id is not None and result.instance_id is None:
            result.instance_id = actions.instance_id
        if actions.instance_id is not None and actions.instance_id == result.instance_id:
            for consequence in actions.consequences:
                if isinstance(consequence, AddTags):
                    for tag in consequence.ids:
                        result.tags.setdefault(tag, []).append(rule.id)
                    continue
                name = target(consequence)
                if name not in result.sources:
                    result.sources[name] = [rule.id]
                    result.consequences.append(consequence)

        if actions.ocr is not None and result.ocr_rule is None:
            if allowed:
                result.ocr, result.ocr_rule = actions.ocr, rule.id
            else:
                result.blocked.append(
                    {"rule": rule.id, "action": Sensitive.OCR, "reason": "not_allowed"}
                )
        if actions.suggest.mode != "none" and result.suggest_rule is None:
            if actions.suggest.mode == "ai" and not allowed:
                result.blocked.append(
                    {"rule": rule.id, "action": Sensitive.AI, "reason": "not_allowed"}
                )
            else:
                result.suggest, result.suggest_rule = actions.suggest, rule.id
        if actions.auto_approve.enabled and result.approve_rule is None:
            if allowed:
                result.auto_approve, result.approve_rule = actions.auto_approve, rule.id
            else:
                result.blocked.append(
                    {"rule": rule.id, "action": Sensitive.APPROVE, "reason": "not_allowed"}
                )
        if actions.auto_export and result.export_rule is None:
            if allowed:
                result.auto_export, result.export_rule = True, rule.id
            else:
                result.blocked.append(
                    {"rule": rule.id, "action": Sensitive.EXPORT, "reason": "not_allowed"}
                )
    return result
