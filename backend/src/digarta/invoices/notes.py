"""Paperless-ngx notes in the task detail view (0.6.5, ADR-0017).

Paperless-ngx offers notes only as list, create and delete (no edit). DIGARTA shows all notes of
a document, creates new ones as Markdown and deletes only the user's own notes; there is no
hidden delete-and-recreate. Access is the same as for the task detail view (own cache or own
transfer, the user's own connection and token). Note texts are untrusted: they are cleaned here
and rendered without HTML in the browser. They are never sent to an AI provider, and audit
events carry no text.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from digarta.audit.service import Outcome, record_event
from digarta.auth.principal import Principal
from digarta.core.crypto import SecretBox
from digarta.invoices import editing
from digarta.invoices.editing import Context, InvoiceEditError
from digarta.outbound.client import OutboundClient
from digarta.outbound.policy import OutboundErrorCode
from digarta.paperless.api import PaperlessError, current_user_id, get_json, send_json

MAX_NOTE_LENGTH: Final = 10_000
# Notes DIGARTA shows per document; Paperless-ngx returns them all at once.
MAX_NOTES: Final = 500
_MAX_NAME_LENGTH: Final = 150
_KEPT_CONTROLS: Final = frozenset("\n\t")
# U+202A-U+202E (embeddings, overrides) and U+2066-U+2069 (isolates), written as code points.
_BIDI_CONTROLS: Final = frozenset(chr(c) for c in [*range(0x202A, 0x202F), *range(0x2066, 0x206A)])


class NoteForbiddenError(Exception):
    """The note belongs to someone else, or DIGARTA cannot tell (``reason``)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class NoteNotFoundError(Exception):
    """No note with this ID on this document."""


@dataclass(frozen=True)
class Note:
    id: int
    text: str
    markdown: bool  # False: stored as plain text (older notes or Paperless-ngx before 3.5)
    created: datetime | None
    author: str | None
    author_id: int | None
    own: bool


def clean_note(value: str, max_length: int = MAX_NOTE_LENGTH) -> str:
    """Line breaks normalised; control characters except newline and tab removed; trimmed."""
    text = value.replace("\r\n", "\n").replace("\r", "\n")
    printable = "".join(
        c for c in text if c in _KEPT_CONTROLS or not (ord(c) < 32 or 0x7F <= ord(c) < 0xA0)
    )
    # Bidi overrides and isolates can hide or reorder text (trojan source); they go too.
    printable = "".join(c for c in printable if c not in _BIDI_CONTROLS)
    return printable.strip()[:max_length]


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _created(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def parse_notes(body: object, own_username: str | None) -> list[Note]:
    """Validated notes, newest first; unusable entries are skipped."""
    if not isinstance(body, list):
        raise InvoiceEditError(OutboundErrorCode.INVALID_RESPONSE.value)
    notes: list[Note] = []
    for raw in body[:MAX_NOTES]:
        if not isinstance(raw, dict):
            continue
        note_id, text = _int(raw.get("id")), raw.get("note")
        if note_id is None or not isinstance(text, str):
            continue
        user = raw.get("user")
        username = user.get("username") if isinstance(user, dict) else None
        author = (
            clean_note(username, _MAX_NAME_LENGTH) or None if isinstance(username, str) else None
        )
        notes.append(
            Note(
                id=note_id,
                text=clean_note(text),
                markdown=raw.get("format") == "markdown",
                created=_created(raw.get("created")),
                author=author,
                author_id=_int(user.get("id")) if isinstance(user, dict) else None,
                own=own_username is not None and author == own_username,
            )
        )
    notes.sort(key=lambda n: (n.created is not None, n.created or datetime.min, n.id), reverse=True)
    return notes


async def _context(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    box: SecretBox | None,
) -> Context:
    return await editing.context(
        db, principal.user_id, instance_id, paperless_id, box, exported=True
    )


def _path(paperless_id: int) -> str:
    return f"documents/{paperless_id}/notes/"


async def _fetch(client: OutboundClient, ctx: Context, paperless_id: int) -> list[Note]:
    try:
        body, _ = await get_json(client, ctx.instance.base_url, _path(paperless_id), ctx.token)
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    return parse_notes(body, ctx.connection.paperless_username)


async def list_notes(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> list[Note]:
    ctx = await _context(db, principal, instance_id, paperless_id, box)
    return await _fetch(client, ctx, paperless_id)


async def add_note(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    text: str,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> list[Note]:
    """Create a Markdown note with the user's own token; returns all notes afterwards."""
    cleaned = clean_note(text)
    if not cleaned:
        raise InvoiceEditError("empty_note")
    ctx = await _context(db, principal, instance_id, paperless_id, box)
    try:
        answer = await send_json(
            client,
            ctx.instance.base_url,
            "POST",
            _path(paperless_id),
            ctx.token,
            {"note": cleaned, "format": "markdown"},
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    await record_event(
        db,
        action="paperless_note.create",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_document",
        object_id=f"{instance_id}:{paperless_id}",
        details={"size_bytes": len(cleaned.encode())},
    )
    await db.commit()
    return parse_notes(answer, ctx.connection.paperless_username)


async def delete_note(
    db: AsyncSession,
    principal: Principal,
    instance_id: uuid.UUID,
    paperless_id: int,
    note_id: int,
    *,
    box: SecretBox | None,
    client: OutboundClient,
) -> list[Note]:
    """Delete one of the user's own notes on this document; returns all notes afterwards.

    The notes are loaded again first: the note must belong to this document, and its author
    must be the token's Paperless-ngx user (checked by ID, live). Otherwise nothing is deleted.
    """
    ctx = await _context(db, principal, instance_id, paperless_id, box)
    notes = await _fetch(client, ctx, paperless_id)
    note = next((n for n in notes if n.id == note_id), None)
    if note is None:
        raise NoteNotFoundError
    try:
        own_id = await current_user_id(client, ctx.instance.base_url, ctx.token)
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    if own_id is None:
        raise NoteForbiddenError("owner_unknown")
    if note.author_id != own_id:
        raise NoteForbiddenError("not_own")
    try:
        answer = await send_json(
            client,
            ctx.instance.base_url,
            "DELETE",
            _path(paperless_id),
            ctx.token,
            None,
            params={"id": note_id},
        )
    except PaperlessError as exc:
        raise InvoiceEditError(exc.code) from None
    await record_event(
        db,
        action="paperless_note.delete",
        outcome=Outcome.SUCCESS,
        actor_user_id=principal.user_id,
        object_type="paperless_document",
        object_id=f"{instance_id}:{paperless_id}",
        details={"target": str(note_id)},
    )
    await db.commit()
    return parse_notes(answer, ctx.connection.paperless_username)
