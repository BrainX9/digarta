"""Validation of Paperless-ngx documents for the invoice cache and list helpers (FR-58)."""

import datetime as dt
import json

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


def _invoice_settings(**values: object) -> InvoiceSettings:
    base: dict[str, object] = {
        "document_type_ids": [],
        "only_open": False,
        "paid_field_id": None,
        "task_field_id": None,
        "invoice_field_id": None,
    }
    return InvoiceSettings(**{**base, **values})


def test_invoice_field_query() -> None:
    """0.10.0 (ADR-0025): documents with the invoice field set to yes, of any type."""
    assert sync.invoice_field_query(_invoice_settings()) is None
    plain = sync.invoice_field_query(_invoice_settings(invoice_field_id=21))
    assert plain is not None
    assert "document_type__id__in" not in plain
    assert json.loads(str(plain["custom_field_query"])) == [21, "exact", True]

    open_only = sync.invoice_field_query(
        _invoice_settings(invoice_field_id=21, only_open=True, paid_field_id=7)
    )
    assert open_only is not None
    assert json.loads(str(open_only["custom_field_query"])) == [
        "AND",
        [
            [21, "exact", True],
            ["OR", [[7, "exact", False], [7, "exists", False], [7, "isnull", True]]],
        ],
    ]


def test_queries_by_type_field_or_both() -> None:
    def kinds(settings: InvoiceSettings, **flags: bool) -> list[str]:
        return [
            "type" if "document_type__id__in" in q else str(q["custom_field_query"])
            for q in sync.queries(settings, **flags)
        ]

    assert kinds(_invoice_settings(document_type_ids=[2])) == ["type"]  # as before 0.10.0
    assert kinds(_invoice_settings(invoice_field_id=21)) == ['[21, "exact", true]']
    both = _invoice_settings(document_type_ids=[2], invoice_field_id=21, task_field_id=22)
    assert kinds(both) == ["type", '[21, "exact", true]', '[22, "exact", true]']
    # A field the connection does not know is left out, the rest still works.
    assert kinds(both, invoice_field=False) == ["type", '[22, "exact", true]']
    assert sync.is_configured(_invoice_settings(invoice_field_id=21))
    assert not sync.is_configured(_invoice_settings())


async def test_a_document_found_twice_is_kept_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """By type and by field at once: one cache row, no duplicate invoice."""
    calls: list[dict[str, object]] = []

    async def answer(*_: object, **kwargs: object) -> tuple[object, str]:
        calls.append(dict(_[-1]) if _ and isinstance(_[-1], dict) else {})
        return {"count": 2, "results": [{"id": 1, "title": "a"}, {"id": 2, "title": "b"}]}, "3"

    monkeypatch.setattr(sync, "get_json", answer)
    settings = _invoice_settings(document_type_ids=[2], invoice_field_id=21)
    result = await sync.fetch(None, "http://paperless", "t", settings)  # type: ignore[arg-type]
    assert [i["paperless_id"] for i in result.items] == [1, 2]
    assert len(calls) == 2  # both queries ran


def test_is_invoice_by_type_or_field() -> None:
    settings = _invoice_settings(document_type_ids=[2], invoice_field_id=21)

    def field(value: object) -> list[dict[str, object]]:
        return [{"field": 21, "value": value}]

    assert listing.is_invoice(settings, 2, [])  # by type
    assert listing.is_invoice(settings, 5, field(True))  # by field
    assert listing.is_invoice(settings, 2, field(True))  # both: still one invoice
    assert not listing.is_invoice(settings, 5, field(False))
    assert not listing.is_invoice(settings, 5, field(None))  # empty is never yes
    assert not listing.is_invoice(settings, 5, [])  # field missing on the document
    assert not listing.is_invoice(settings, 5, field("true"))  # only a real boolean yes
    assert not listing.is_invoice(settings, None, field(1))
    assert not listing.is_invoice(_invoice_settings(document_type_ids=[2]), 5, field(True))
