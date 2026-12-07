"""The default tag of a Paperless-ngx instance (0.7.0, ADR-0020).

Before every export DIGARTA looks the configured name up with the user's own token: exactly
one tag of that name (case does not matter) is used; none is created once, without an owner
(so every user can see it) and without automatic matching; several are an error instead of a
guess. A per-instance database lock serialises the creation, so parallel exports do not
create duplicates.
"""

import hashlib
import uuid
from typing import Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.outbound.client import OutboundClient
from digarta.paperless.api import (
    PaperlessError,
    PaperlessErrorCode,
    clean_text,
    get_json,
    send_json,
)
from digarta.paperless.similarity import exact_key

MAX_TAG_NAME_LENGTH: Final = 128
# Paperless-ngx: 0 = no automatic assignment (the default "auto" would tag other documents).
MATCH_NONE: Final = 0


class TagError(Exception):
    """``code``: default_tag_ambiguous, default_tag_forbidden, default_tag_invalid, or a
    Paperless-ngx/outbound code (the export is then not started)."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def clean_name(name: str) -> str:
    return " ".join(clean_text(name, MAX_TAG_NAME_LENGTH).split())


async def _find(client: OutboundClient, base_url: str, token: str, name: str) -> list[int]:
    body, _ = await get_json(
        client, base_url, "tags/", token, {"name__iexact": name, "page_size": 25}
    )
    results = body.get("results") if isinstance(body, dict) else None
    found = []
    for item in results if isinstance(results, list) else []:
        if not isinstance(item, dict):
            continue
        tag_id, tag_name = item.get("id"), item.get("name")
        if (
            isinstance(tag_id, int)
            and not isinstance(tag_id, bool)
            and isinstance(tag_name, str)
            and exact_key(tag_name) == exact_key(name)
        ):
            found.append(tag_id)
    return found


async def _lock(db: AsyncSession, instance_id: uuid.UUID, name: str) -> None:
    digest = hashlib.sha256(f"default-tag:{instance_id}:{exact_key(name)}".encode()).digest()
    key = int.from_bytes(digest[:8], "big", signed=True)
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


async def ensure_tag(
    db: AsyncSession,
    client: OutboundClient,
    *,
    instance_id: uuid.UUID,
    base_url: str,
    token: str,
    name: str,
) -> int:
    """The ID of the tag ``name`` in this instance, created if missing."""
    wanted = clean_name(name)
    if not wanted:
        raise TagError("default_tag_invalid")
    try:
        found = await _find(client, base_url, token, wanted)
        if len(found) > 1:
            raise TagError("default_tag_ambiguous")
        if found:
            return found[0]
        await _lock(db, instance_id, wanted)
        found = await _find(client, base_url, token, wanted)  # someone else may have been first
        if len(found) > 1:
            raise TagError("default_tag_ambiguous")
        if found:
            return found[0]
        try:
            answer = await send_json(
                client,
                base_url,
                "POST",
                "tags/",
                token,
                {"name": wanted, "owner": None, "matching_algorithm": MATCH_NONE},
            )
        except PaperlessError as exc:
            if exc.code == PaperlessErrorCode.PERMISSION_DENIED:
                raise TagError("default_tag_forbidden") from None
            if exc.code == PaperlessErrorCode.REJECTED:
                # Created by someone we cannot see, or refused: look once more.
                found = await _find(client, base_url, token, wanted)
                if len(found) == 1:
                    return found[0]
                raise TagError("default_tag_forbidden") from None
            raise
    except PaperlessError as exc:
        if exc.code == PaperlessErrorCode.PERMISSION_DENIED:
            raise TagError("default_tag_forbidden") from None
        raise TagError(exc.code) from None
    tag_id = answer.get("id") if isinstance(answer, dict) else None
    if not isinstance(tag_id, int) or isinstance(tag_id, bool):
        raise TagError("invalid_response")
    return tag_id
