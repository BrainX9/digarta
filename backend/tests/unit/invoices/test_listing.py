"""Helpers of the invoice list: money, due dates, filter choices (0.3.0)."""

import datetime as dt
import uuid
from decimal import Decimal

from digarta.invoices import listing
from digarta.invoices.listing import DueState, Named


def test_money() -> None:
    assert listing.money("EUR12.50", "CHF") == ("EUR", Decimal("12.50"))
    assert listing.money("-3", "CHF") == ("CHF", Decimal(-3))
    assert listing.money("12,50", "EUR") is None
    assert listing.money(None, "EUR") is None


def test_due_dates() -> None:
    assert listing.due_date("2026-02-30") is None
    assert listing.due_date(20261205) is None
    today = dt.date(2026, 12, 5)
    assert listing.due_state(True, dt.date(2026, 1, 1), today) is DueState.PAID
    assert listing.due_state(False, None, today) is DueState.NONE
    assert listing.due_state(False, today, today) is DueState.TODAY


def _row(correspondent: Named | None) -> listing.InvoiceRow:
    return listing.InvoiceRow(
        instance_id=uuid.uuid4(),
        instance_name="Heim",
        paperless_url="",
        paperless_id=1,
        title="t",
        correspondent=correspondent,
        document_type=None,
        created=None,
        paid=False,
        amount=None,
        payment_method=None,
        paid_on=None,
    )


def test_options_skip_missing_and_sort_by_name() -> None:
    rows = [_row(Named(2, "b")), _row(None), _row(Named(1, "B")), _row(Named(2, "b"))]
    assert listing._options(rows, "correspondent") == [Named(1, "B"), Named(2, "b")]
