"""Validation of Paperless-ngx documents for the invoice cache and list helpers (FR-58)."""

import datetime as dt

import pytest

from digarta.invoices import listing, sync
from digarta.invoices.models import InvoiceSettings
from digarta.paperless.metadata import MetadataKind


def test_parse_document_keeps_only_valid_values() -> None:
    raw = {
        "id": 5,
        "title": " Rechnung​ ",
        "correspondent": True,
        "document_type": 2,
        "created": "2026-11-30",
        "modified": "2026-12-01T10:00:00Z",
        "custom_fields": [
            {"field": 1, "value": True},
            {"field": 2, "value": 3.5},
            {"field": 3, "value": "x" * 3000},
            {"field": 4, "value": [1, 2]},
            {"field": 5, "value": {"nested": 1}},
            {"field": 6, "value": [0]},
            {"field": "x", "value": 1},
            "junk",
        ],
    }
    item = sync.parse_document(raw)
    assert item is not None
    assert (item["title"], item["correspondent_id"], item["document_type_id"]) == (
        "Rechnung",
        None,
        2,
    )
    assert item["created"] == dt.date(2026, 11, 30)
    assert item["custom_fields"] == [
        {"field": 1, "value": True},
        {"field": 2, "value": 3.5},
        {"field": 4, "value": [1, 2]},
    ]
    assert sync.parse_document("x") is None
    assert sync.parse_document({"id": 1, "title": 2}) is None
    bare = sync.parse_document({"id": 1, "title": "t"})
    assert bare is not None
    assert (bare["created"], bare["modified"], bare["custom_fields"]) == (None, None, [])
    bad_dates = sync.parse_document({"id": 1, "title": "t", "created": "x", "modified": "y"})
    assert bad_dates is not None
    assert (bad_dates["created"], bad_dates["modified"]) == (None, None)


def test_query_for_open_invoices_needs_the_paid_field() -> None:
    settings = InvoiceSettings(document_type_ids=[3, 2], only_open=True, paid_field_id=None)
    params = sync.query(settings)
    assert params["document_type__id__in"] == "2,3"
    assert "custom_field_query" not in params


def test_list_helpers() -> None:
    assert listing._value([{"field": 1, "value": "a"}], None) is None
    assert listing._named({}, MetadataKind.CORRESPONDENT, 4) == listing.Named(4, "#4")
    assert listing._named({}, MetadataKind.CORRESPONDENT, None) is None
    options: tuple[str, dict[str, object]] = (
        "Zahlungsart",
        {"select_options": ["junk", {"id": "o1", "label": "Bar"}]},
    )
    assert listing._option(options, "o1") == "Bar"
    assert listing._option(options, "o9") == "o9"
    assert listing._option(None, 5) is None


async def test_ignored_page_parameters_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    from digarta.paperless.api import PaperlessError

    async def same_page(*_: object, **__: object) -> tuple[object, str]:
        return {"count": 60, "results": [{"id": i, "title": "t"} for i in range(1, 26)]}, "3.5.1"

    monkeypatch.setattr(sync, "get_json", same_page)
    settings = InvoiceSettings(document_type_ids=[2], only_open=False, paid_field_id=None)
    with pytest.raises(PaperlessError) as caught:
        await sync.fetch(None, "http://paperless", "t", settings)  # type: ignore[arg-type]
    assert caught.value.code == "pagination_ignored"
