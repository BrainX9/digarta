"""Validation of revision content against known Paperless-ngx metadata (#28)."""

import uuid
from typing import Any

import pytest
from pydantic import ValidationError

from digarta.documents.metadata import KnownMetadata, RevisionContent, clean, validate

INSTANCE = uuid.UUID("01a23900-0000-7000-8000-000000000001")
KNOWN = KnownMetadata.from_items(
    [
        ("correspondent", 1, {}),
        ("document_type", 2, {}),
        ("tag", 3, {}),
        ("tag", 4, {}),
        ("custom_field", 10, {"data_type": "string"}),
        ("custom_field", 11, {"data_type": "longtext"}),
        ("custom_field", 12, {"data_type": "url"}),
        ("custom_field", 13, {"data_type": "date"}),
        ("custom_field", 14, {"data_type": "boolean"}),
        ("custom_field", 15, {"data_type": "integer"}),
        ("custom_field", 16, {"data_type": "float"}),
        ("custom_field", 17, {"data_type": "monetary"}),
        (
            "custom_field",
            18,
            {"data_type": "select", "select_options": [{"id": "o1", "label": "Open"}, "bad"]},
        ),
        ("custom_field", 19, {"data_type": "documentlink"}),
        ("custom_field", 20, {"data_type": "future_type"}),
    ]
)


def _content(**fields: Any) -> RevisionContent:
    return RevisionContent.model_validate(
        {"instance_id": str(INSTANCE), "title": "Rechnung", **fields}
    )


def _codes(content: RevisionContent) -> list[tuple[str, str]]:
    return [(e.field, e.code) for e in validate(content, KNOWN)]


def test_complete_content_is_valid() -> None:
    content = _content(
        created="2026-11-30",
        correspondent=1,
        document_type=2,
        tags=[4, 3],
        archive_serial_number=4294967295,
        custom_fields=[
            {"field": 10, "value": "Kunde 4711"},
            {"field": 11, "value": "Zeile 1\nZeile 2"},
            {"field": 12, "value": "https://example.org/x"},
            {"field": 13, "value": "2026-12-01"},
            {"field": 14, "value": False},
            {"field": 15, "value": -5},
            {"field": 16, "value": 2.5},
            {"field": 17, "value": "EUR12.50"},
            {"field": 18, "value": "o1"},
            {"field": 19, "value": [1, 2]},
            {"field": 10, "value": None},
        ][:10],
    )
    assert _codes(content) == []
    canonical = content.canonical()
    assert canonical["tags"] == [3, 4]
    assert canonical["created"] == "2026-11-30"
    fields = canonical["custom_fields"]
    assert isinstance(fields, list)
    assert [f["field"] for f in fields] == list(range(10, 20))


def test_empty_values_are_allowed() -> None:
    assert (
        _codes(_content(custom_fields=[{"field": f, "value": None} for f in range(10, 20)])) == []
    )


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        (10, "x" * 129, "invalid_text"),
        (10, 5, "invalid_text"),
        (10, "tab\tand\x00null", "invalid_text"),
        (11, "x" * 10_001, "invalid_text"),
        (11, "bell\x07", "invalid_text"),
        (12, "ftp://example.org", "invalid_url"),
        (12, "https://", "invalid_url"),
        (12, "https://example.org/" + "x" * 200, "invalid_url"),
        (12, 3, "invalid_url"),
        (13, "2026-02-30", "invalid_date"),
        (13, "30.11.2026", "invalid_date"),
        (13, 20261130, "invalid_date"),
        (14, "true", "invalid_boolean"),
        (15, True, "invalid_integer"),
        (15, 2**31, "invalid_integer"),
        (15, 1.5, "invalid_integer"),
        (16, "1.5", "invalid_number"),
        (16, True, "invalid_number"),
        (17, "12,50 EUR", "invalid_amount"),
        (17, "eur12.50", "invalid_amount"),
        (17, 12.5, "invalid_amount"),
        (18, "o2", "unknown_option"),
        (18, 1, "unknown_option"),
        (19, [0], "invalid_document_links"),
        (19, [1, 1], "invalid_document_links"),
        (19, list(range(1, 22)), "invalid_document_links"),
        (19, [True], "invalid_document_links"),
        (19, "1", "invalid_document_links"),
        (20, "x", "unsupported_field_type"),
    ],
)
def test_invalid_values(field: int, value: object, code: str) -> None:
    assert _codes(_content(custom_fields=[{"field": field, "value": value}])) == [
        ("custom_fields[0].value", code)
    ]


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"correspondent": 9}, [("correspondent", "unknown_correspondent")]),
        ({"document_type": 9}, [("document_type", "unknown_document_type")]),
        ({"tags": [3, 9]}, [("tags[1]", "unknown_tag")]),
        ({"tags": [3, 3]}, [("tags", "duplicate")]),
        (
            {"custom_fields": [{"field": 10, "value": "a"}, {"field": 10, "value": "b"}]},
            [("custom_fields[1]", "duplicate")],
        ),
        ({"custom_fields": [{"field": 99}]}, [("custom_fields[0]", "unknown_custom_field")]),
        ({"title": "\x00​ "}, [("title", "required")]),
    ],
)
def test_unknown_ids_and_duplicates(
    fields: dict[str, object], expected: list[tuple[str, str]]
) -> None:
    assert _codes(_content(**fields)) == expected


@pytest.mark.parametrize(
    "fields",
    [
        {"title": ""},
        {"title": "x" * 129},
        {"tags": list(range(1, 102))},
        {"tags": [0]},
        {"tags": ["3"]},
        {"archive_serial_number": -1},
        {"archive_serial_number": 2**32},
        {"archive_serial_number": "5"},
        {"custom_fields": [{"field": 1, "value": 1}] * 51},
        {"unexpected": 1},
        {"created": "yesterday"},
    ],
)
def test_structure_is_validated(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _content(**fields)


def test_title_is_cleaned_in_the_canonical_form() -> None:
    assert _content(title="  Rechnung​ März ").canonical()["title"] == "Rechnung März"


def test_clean_keeps_newlines_only_when_asked() -> None:
    assert clean("a\nb\tc\x00", 10) == "abc"
    assert clean("a\nb\tc\x00", 10, keep_newlines=True) == "a\nb\tc"
