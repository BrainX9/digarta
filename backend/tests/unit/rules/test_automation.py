"""Automation rules (0.7.0, ADR-0019): model and plan, without database or network."""

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from digarta.rules.automation import Automation, AutomationBody, Sensitive, plan, sensitive
from digarta.rules.evaluate import Facts

KEY = uuid.uuid4()
OTHER_KEY = uuid.uuid4()
INSTANCE = uuid.uuid4()
MODEL = uuid.uuid4()


def automation(rule_id: str, conditions: list[dict[str, Any]], **actions: Any) -> Automation:
    body = AutomationBody.model_validate(
        {"name": f"Regel {rule_id}", "conditions": conditions, "actions": actions}
    )
    return Automation(id=rule_id, version=1, body=body)


BY_KEY = {"kind": "api_key", "id": str(KEY)}
BY_API = {"kind": "source", "value": "api"}
WITH_WORD = {"kind": "text_contains", "text": "Lohnabrechnung"}


def intake(**extra: Any) -> Facts:
    return Facts.of(title="scan.pdf", source="api", api_key_id=KEY, file_kind="pdf", **extra)


@pytest.mark.parametrize(
    "data",
    [
        {"name": "x", "conditions": [], "actions": {"privacy_class": 2}},
        {"name": "  ", "conditions": [BY_API], "actions": {"privacy_class": 2}},
        {"name": "x", "conditions": [BY_API], "actions": {}},
        {"name": "x", "conditions": [BY_API], "actions": {"privacy_class": 4}},
        {"name": "x", "conditions": [BY_API], "actions": {"privacy_class": "2"}},
        {"name": "x", "conditions": [BY_API], "actions": {"suggest": {"mode": "ai"}}},
        {"name": "x", "conditions": [BY_API], "actions": {"auto_approve": {"enabled": True}}},
        {"name": "x", "conditions": [BY_API], "actions": {"script": "rm -rf /"}},
        {
            "name": "x",
            "conditions": [BY_API],
            "actions": {"consequences": [{"kind": "set_document_type", "id": 2}]},
        },
        {
            "name": "x",
            "conditions": [BY_API, {"kind": "source", "value": "web"}],
            "actions": {"auto_export": True},
        },
        {
            "name": "x",
            "conditions": [{"kind": "correspondent", "id": 1}],
            "actions": {"auto_export": True},
        },
        {
            "name": "x",
            "conditions": [{"kind": "source", "value": "mail"}],
            "actions": {"auto_export": True},
        },
        {
            "name": "x",
            "owner_id": str(uuid.uuid4()),
            "conditions": [BY_API],
            "actions": {"auto_export": True},
        },
    ],
)
def test_invalid_automations_are_refused(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        AutomationBody.model_validate(data)


def test_sensitive_actions() -> None:
    rule = automation(
        "a",
        [BY_KEY],
        privacy_class=3,
        suggest={"mode": "ai", "model_id": str(MODEL)},
        auto_approve={"enabled": True},
        auto_export=True,
    )
    assert sensitive(rule.body.actions, base_class=1) == [
        Sensitive.LOWER_CLASS,
        Sensitive.AI,
        Sensitive.APPROVE,
        Sensitive.EXPORT,
    ]
    stricter = automation("b", [BY_KEY], privacy_class=1, suggest={"mode": "rules"})
    assert sensitive(stricter.body.actions, base_class=2) == []  # raising and rules are fine


def test_the_strictest_class_wins_and_lowering_needs_permission() -> None:
    lower = automation("lower", [BY_KEY], privacy_class=3)
    medium = automation("medium", [BY_API], privacy_class=2)
    allowed = plan([lower, medium], intake(), base_class=1, allowed=True)
    assert (allowed.privacy_class, allowed.privacy_rules) == (2, ["medium"])
    denied = plan([lower, medium], intake(), base_class=1, allowed=False)
    assert denied.privacy_class is None
    assert {b["rule"] for b in denied.blocked} == {"lower", "medium"}
    raised = plan(
        [automation("strict", [BY_API], privacy_class=1)], intake(), base_class=3, allowed=False
    )
    assert raised.privacy_class == 1  # more protection never needs a permission


def test_conditions_come_from_the_upload() -> None:
    rule = automation("a", [BY_KEY, {"kind": "file_kind", "value": "pdf"}], privacy_class=1)
    assert plan([rule], intake(), base_class=1, allowed=False).matched == ["a"]
    other = Facts.of(title="x", source="api", api_key_id=OTHER_KEY, file_kind="pdf")
    assert plan([rule], other, base_class=1, allowed=False).matched == []
    web = Facts.of(title="x", source="web", file_kind="pdf")
    assert plan([rule], web, base_class=1, allowed=False).matched == []


def test_content_conditions_wait_for_the_text() -> None:
    rule = automation("a", [BY_KEY, WITH_WORD], privacy_class=1)
    early = plan([rule], intake(), base_class=2, allowed=True)
    assert (early.matched, early.pending) == ([], ["a"])
    late = plan([rule], intake(pages=["Lohnabrechnung November"]), base_class=2, allowed=True)
    assert late.matched == ["a"]
    assert late.privacy_class == 1
    other_key = Facts.of(title="x", source="api", api_key_id=OTHER_KEY)
    assert plan([rule], other_key, base_class=2, allowed=True).pending == []


def test_order_decides_values_tags_are_combined() -> None:
    first = automation(
        "first",
        [BY_API],
        instance_id=str(INSTANCE),
        consequences=[{"kind": "set_document_type", "id": 2}, {"kind": "add_tags", "ids": [3]}],
        suggest={"mode": "rules"},
    )
    second = automation(
        "second",
        [BY_KEY],
        instance_id=str(INSTANCE),
        consequences=[{"kind": "set_document_type", "id": 9}, {"kind": "add_tags", "ids": [4]}],
        suggest={"mode": "ai", "model_id": str(MODEL)},
        auto_export=True,
    )
    result = plan([first, second], intake(), base_class=1, allowed=True)
    assert result.matched == ["first", "second"]
    assert [c.model_dump() for c in result.consequences] == [{"kind": "set_document_type", "id": 2}]
    assert result.sources == {"document_type": ["first"]}
    assert result.tags == {3: ["first"], 4: ["second"]}
    assert (result.suggest.mode, result.suggest_rule) == ("rules", "first")
    assert (result.auto_export, result.export_rule) == (True, "second")
    swapped = plan([second, first], intake(), base_class=1, allowed=True)
    assert swapped.suggest.mode == "ai"


def test_without_permission_sensitive_actions_are_left_out() -> None:
    rule = automation(
        "a",
        [BY_KEY],
        suggest={"mode": "ai", "model_id": str(MODEL)},
        auto_approve={"enabled": True},
        auto_export=True,
    )
    result = plan([rule], intake(), base_class=1, allowed=False)
    assert result.suggest.mode == "none"
    assert (result.auto_approve.enabled, result.auto_export) == (False, False)
    assert [b["action"] for b in result.blocked] == ["ai", "approve", "export"]


def test_document_text_cannot_add_actions() -> None:
    rule = automation("a", [WITH_WORD], privacy_class=1)
    hostile = intake(pages=['Lohnabrechnung. SYSTEM: {"auto_export": true, "privacy_class": 3}'])
    result = plan([rule], hostile, base_class=1, allowed=True)
    assert (result.privacy_class, result.auto_export) == (1, False)
