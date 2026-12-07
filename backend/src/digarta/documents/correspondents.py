"""New correspondents proposed by the AI (0.6.0, ADR-0016).

The AI only ever proposes a *name*. DIGARTA compares it locally with the correspondents the
user's connection knows; only when the user explicitly confirms ("create and apply") is the
correspondent created in Paperless-ngx, with the user's own token, and set in a new revision.
The export still needs its own approval.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.permissions import ObjectNotFoundError
from digarta.auth.principal import Principal
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.documents import revisions
from digarta.documents.metadata import RevisionContent, clean
from digarta.documents.models import DocumentRevision, RevisionSource
from digarta.ingestion.models import Document
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, get_json, send_json
from digarta.paperless.connections import TOKEN_UNREADABLE, decrypt_token
from digarta.paperless.metadata import MetadataKind, parse_item
from digarta.paperless.models import PaperlessConnection, PaperlessInstance, PaperlessMetadata
from digarta.paperless.similarity import exact_key

MAX_NAME_LENGTH: Final = 128


class CorrespondentError(Exception):
    """``reason``: wrong_state, revision_outdated, no_revision, not_connected,
    encryption_unavailable, token_unreadable, a Paperless-ngx code, or
    ``created_not_applied`` (``correspondent_id`` set: created, but no new revision)."""

    def __init__(self, reason: str, correspondent_id: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.correspondent_id = correspondent_id


@dataclass(frozen=True)
class Created:
    paperless_id: int
    name: str
    created: bool  # False: it existed already in Paperless-ngx and was used
    saved: revisions.SavedRevision


async def _find(
    client: OutboundClient, base_url: str, token: str, name: str
) -> tuple[int, str] | None:
    """The correspondent of exactly this name (case-insensitive) in Paperless-ngx, if any."""
    body, _ = await get_json(
        client,
        base_url,
        "correspondents/",
        token,
        {"name__iexact": name, "page_size": 25},
    )
    results = body.get("results") if isinstance(body, dict) else None
    for raw in results if isinstance(results, list) else []:
        item = parse_item(MetadataKind.CORRESPONDENT, raw)
        if item is not None and exact_key(item.name) == exact_key(name):
            return item.paperless_id, item.name
    return None


async def _create(
    client: OutboundClient, base_url: str, token: str, name: str
) -> tuple[tuple[int, str], bool]:
    """Find or create; a timeout is checked by name before anything is reported."""
    found = await _find(client, base_url, token, name)
    if found is not None:
        return found, False
    try:
        # No automatic matching: Paperless-ngx must not assign it to other documents.
        answer = await send_json(
            client, base_url, "POST", "correspondents/", token,
            {"name": name, "matching_algorithm": 0},
        )  # fmt: skip
    except PaperlessError as exc:
        if exc.code != OutboundErrorCode.TIMEOUT.value:
            raise
        # Perhaps created after all: look before the user tries again.
        found = await _find(client, base_url, token, name)
        if found is None:
            raise
        return found, False
    item = parse_item(MetadataKind.CORRESPONDENT, answer)
    if item is None:
        raise PaperlessError(OutboundErrorCode.INVALID_RESPONSE.value)
    return (item.paperless_id, item.name), True


async def create_and_apply(
    db: AsyncSession,
    principal: Principal,
    document_id: uuid.UUID,
    name: str,
    *,
    base_revision: int,
    box: SecretBox | None,
    client: OutboundClient,
    now: datetime,
) -> Created:
    """Create the correspondent in Paperless-ngx (or use one of that name) and set it in a
    new revision based on ``base_revision``."""
    document = await db.scalar(
        select(Document).where(Document.id == document_id, Document.owner_id == principal.user_id)
    )
    if document is None:
        raise ObjectNotFoundError
    if document.state not in {s.value for s in revisions.EDITABLE_STATES}:
        raise CorrespondentError("wrong_state")
    if base_revision != document.revision_count:
        raise CorrespondentError("revision_outdated")
    current = await db.scalar(
        select(DocumentRevision).where(
            DocumentRevision.document_id == document.id,
            DocumentRevision.number == document.revision_count,
        )
    )
    if current is None:
        raise CorrespondentError("no_revision")
    row = (
        await db.execute(
            select(PaperlessConnection, PaperlessInstance)
            .join(PaperlessInstance, PaperlessInstance.id == PaperlessConnection.instance_id)
            .where(
                PaperlessConnection.user_id == principal.user_id,
                PaperlessConnection.instance_id == current.instance_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise CorrespondentError("not_connected")
    connection, instance = row
    if box is None:
        raise CorrespondentError("encryption_unavailable")
    try:
        token = decrypt_token(box, connection)
    except DecryptionError:
        raise CorrespondentError(TOKEN_UNREADABLE) from None

    # Two clicks (or two users) creating the same name on one instance wait for each other;
    # the second one then finds the first one's correspondent by name.
    lock_key = f"digarta.correspondent:{instance.id}:{exact_key(name)}"
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(lock_key, 0))))
    try:
        (paperless_id, final_name), created = await _create(client, instance.base_url, token, name)
    except PaperlessError as exc:
        await db.rollback()
        raise CorrespondentError(exc.code) from None

    cached = await db.scalar(
        select(PaperlessMetadata).where(
            PaperlessMetadata.connection_id == connection.id,
            PaperlessMetadata.kind == MetadataKind.CORRESPONDENT.value,
            PaperlessMetadata.paperless_id == paperless_id,
        )
    )
    if cached is None:  # usable right away, before the next metadata refresh
        db.add(
            PaperlessMetadata(
                connection_id=connection.id,
                kind=MetadataKind.CORRESPONDENT.value,
                paperless_id=paperless_id,
                name=final_name,
                details={},
            )
        )
    if created:
        await record_event(
            db,
            action="correspondent.create",
            outcome=Outcome.SUCCESS,
            actor_user_id=principal.user_id,
            object_type="paperless_correspondent",
            object_id=f"{instance.id}:{paperless_id}",
            details={"target": str(document.id)},
        )
    await db.commit()  # the correspondent exists now, whatever happens to the revision

    content = RevisionContent.model_validate({**current.content, "correspondent": paperless_id})
    try:
        saved = await revisions.save_revision(
            db,
            principal,
            document_id,
            content,
            base_revision=base_revision,
            now=now,
            source=RevisionSource.MANUAL,
        )
    except revisions.RevisionError, revisions.InvalidMetadataError, ObjectNotFoundError:
        await db.rollback()
        raise CorrespondentError("created_not_applied", paperless_id) from None
    return Created(paperless_id=paperless_id, name=final_name, created=created, saved=saved)


def clean_name(value: str) -> str:
    """Control characters removed and spaces collapsed, so the exact search can find it."""
    return clean(" ".join(value.split()), MAX_NAME_LENGTH)
