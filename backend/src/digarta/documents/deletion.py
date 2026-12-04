"""Deleting a document in DIGARTA (0.2.0): the row and everything belonging to it.

Decided by the Product Owner: the row is removed completely (the same file can be uploaded
again). Revisions, approvals and export attempts, text, chat and e-mail attachment rows go with
it through their foreign keys; the files are removed afterwards with the same function the
retention job uses. Paperless-ngx is never contacted: a transferred document stays there.

Not while an export runs (the transfer must finish or be reconciled first). During OCR or an AI
suggestion it is allowed; those jobs find no document and stop quietly.
"""

import uuid
from typing import Final

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.ingestion.models import Document, DocumentState
from digarta.storage.files import delete_document_files
from digarta.storage.layout import StorageLayout

S = DocumentState
EXPORT_RUNNING: Final = frozenset({S.EXPORTING, S.EXPORT_VERIFYING, S.RECONCILING})


class DeleteError(Exception):
    """``reason``: export_running."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def delete_document(
    db: AsyncSession, principal: Principal, document_id: uuid.UUID, layout: StorageLayout
) -> None:
    document = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.owner_id == principal.user_id)
        .with_for_update()
    )
    if document is None:
        raise ObjectNotFoundError
    state = DocumentState(document.state)
    if state in EXPORT_RUNNING:
        raise DeleteError("export_running")
    # Documents taken over from this e-mail stay; they only lose the link to it.
    await db.execute(
        update(Document).where(Document.parent_id == document_id).values(parent_id=None)
    )
    await record_event(
        db,
        action="document.delete",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="document",
        object_id=str(document_id),
        details={"stage": state.value, "file_kind": document.kind},
    )
    await db.delete(document)
    await db.commit()
    await delete_document_files(layout, document_id)
