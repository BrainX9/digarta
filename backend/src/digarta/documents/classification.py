"""Changing a document's privacy class (0.5.0, ADR-0014).

Only the owner can change it (admins do not see other users' documents). Raising the
protection (towards class 1) takes effect for the next transfer at once. Lowering it needs an
explicit confirmation and a signed-in session (not an API key); everything derived from the
document then follows the new class (decided by the PO). Data already sent to a model cannot be
called back by any change here.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai.privacy import PrivacyClass
from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.ingestion.models import Document


class ClassificationError(Exception):
    """``reason``: confirmation_required or session_required."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def set_privacy_class(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    value: PrivacyClass,
    *,
    confirm_downgrade: bool,
) -> Document:
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.owner_id == principal.user_id)
        .with_for_update(key_share=True)
    )
    if document is None:
        raise ObjectNotFoundError
    previous = document.privacy_class
    if int(value) == previous:
        return document
    if int(value) > previous:  # less protection
        if not confirm_downgrade:
            raise ClassificationError("confirmation_required")
        if principal.auth_method != "session":
            raise ClassificationError("session_required")
    document.privacy_class = int(value)
    await record_event(
        db,
        action="document.privacy_class",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="document",
        object_id=str(document.id),
        details={"privacy_class": int(value), "previous_class": previous},
    )
    await db.commit()
    await db.refresh(document)
    return document
