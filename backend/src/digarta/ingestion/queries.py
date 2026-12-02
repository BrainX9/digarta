"""Read access to a user's own documents. Ownership is part of every query (no admin bypass)."""

import uuid
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.ingestion.models import Document

MAX_PAGE_SIZE: Final = 100


async def list_documents(
    db: AsyncSession, principal: Principal, *, limit: int, before: uuid.UUID | None
) -> tuple[list[Document], uuid.UUID | None]:
    """Newest first (UUIDv7 ids are time-ordered); keyset pagination with ``before``.

    Returns the page and the cursor for the next page (``None`` on the last page).
    """
    query = select(Document).where(Document.owner_id == principal.user_id)
    if before is not None:
        query = query.where(Document.id < before)
    rows = list(await db.scalars(query.order_by(Document.id.desc()).limit(limit + 1)))
    page = rows[:limit]
    return page, (page[-1].id if len(rows) > limit else None)


async def get_document(db: AsyncSession, principal: Principal, document_id: uuid.UUID) -> Document:
    """The principal's document; unknown and foreign ids are indistinguishable."""
    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == principal.user_id)
    )
    if document is None:
        raise ObjectNotFoundError
    return document
