"""Personal view of the invoice list: columns (0.4.0) and status filter (0.9.0), ADR-0013.

Only the fixed invoice columns can be chosen: they mean the same on every instance (the field
roles), so no instance-specific custom field ID or name is stored. "title" is mandatory, so
every row can still be opened; the selection checkbox is not a column and always shown.
Unknown stored entries (for example from a later version) are dropped when read.

The last chosen status filter (all, open, paid) is kept per user across sessions; an unknown
or missing stored value means "all", the list's default.
"""

import uuid
from collections.abc import Sequence
from typing import Final

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.invoices.listing import PaidFilter
from digarta.users.models import User

COLUMNS: Final = (
    "title",
    "correspondent",
    "type",
    "date",
    "amount",
    "due",
    "status",
    "method",
    "paid_on",
    "instance",
)
DEFAULT_COLUMNS: Final = (
    "title",
    "correspondent",
    "type",
    "date",
    "amount",
    "due",
    "status",
    "method",
    "instance",
)
REQUIRED: Final = "title"
KEY: Final = "invoice_columns"
STATUS_KEY: Final = "invoice_status"


class ViewError(Exception):
    """``reason``: unknown_column, duplicate_column or title_required."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _clean(stored: object) -> list[str] | None:
    if not isinstance(stored, list):
        return None
    columns = [c for c in dict.fromkeys(stored) if isinstance(c, str) and c in COLUMNS]
    return columns if REQUIRED in columns else None


async def columns(db: AsyncSession, user_id: uuid.UUID) -> tuple[list[str], bool]:
    """The user's columns in order, and whether they are the default."""
    user = await db.get_one(User, user_id)
    chosen = _clean((user.preferences or {}).get(KEY))
    return (chosen, False) if chosen is not None else (list(DEFAULT_COLUMNS), True)


async def save(db: AsyncSession, user_id: uuid.UUID, chosen: Sequence[str] | None) -> None:
    """Store the user's own columns; ``None`` restores the default."""
    if chosen is not None:
        if any(c not in COLUMNS for c in chosen):
            raise ViewError("unknown_column")
        if len(set(chosen)) != len(chosen):
            raise ViewError("duplicate_column")
        if REQUIRED not in chosen:
            raise ViewError("title_required")
    user = await db.get_one(User, user_id)
    preferences = {k: v for k, v in (user.preferences or {}).items() if k != KEY}
    if chosen is not None:
        preferences[KEY] = list(chosen)
    user.preferences = preferences  # a new dict, so the JSONB change is noticed
    await db.commit()


async def status(db: AsyncSession, user_id: uuid.UUID) -> PaidFilter:
    """The user's last status filter; "all" for new users and unknown stored values."""
    # Fresh from the database: save_status changes the row with a plain UPDATE.
    user = await db.get_one(User, user_id, populate_existing=True)
    stored = (user.preferences or {}).get(STATUS_KEY)
    try:
        return PaidFilter(stored) if isinstance(stored, str) else PaidFilter.ALL
    except ValueError:
        return PaidFilter.ALL


async def save_status(db: AsyncSession, user_id: uuid.UUID, chosen: PaidFilter) -> None:
    """Store the user's status filter ("all" too, so a reset is remembered).

    One atomic JSONB merge, so a parallel column change of the same user is not lost.
    """
    await db.execute(
        update(User)
        .where(User.id == user_id)
        .values(
            preferences=func.coalesce(User.preferences, func.jsonb_build_object()).op("||")(
                func.jsonb_build_object(STATUS_KEY, chosen.value)
            )
        )
    )
    await db.commit()
