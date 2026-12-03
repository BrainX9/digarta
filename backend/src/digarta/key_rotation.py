"""Rotate the master key (ADR-0005, #39): re-encrypt every stored secret with a new key.

All Paperless-ngx tokens and AI provider keys are decrypted with the current key and encrypted
with the new one in a single transaction. Rows already encrypted with the new key are skipped,
so a repeated run is harmless. If any row can be read with neither key, nothing is changed.
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from digarta.ai import admin
from digarta.ai.models import AIProviderRecord
from digarta.audit.service import Outcome, record_event
from digarta.core.crypto import DecryptionError, SecretBox
from digarta.paperless import connections
from digarta.paperless.models import PaperlessConnection


class RotationError(Exception):
    """A stored secret can be read with neither key; nothing was changed."""


@dataclass(frozen=True)
class RotationResult:
    rotated: int
    already_new: int


def _reencrypt(
    ciphertext: bytes, key_id: str, data: bytes, old: SecretBox, new: SecretBox
) -> bytes | None:
    """The new ciphertext, or ``None`` if the row already uses the new key."""
    if key_id == new.key_id:
        new.decrypt(ciphertext, key_id, data)  # must still be readable
        return None
    return new.encrypt(old.decrypt(ciphertext, key_id, data), data)


async def rotate(db: AsyncSession, old: SecretBox, new: SecretBox) -> RotationResult:
    rotated = already = 0
    try:
        for connection in await db.scalars(select(PaperlessConnection).with_for_update()):
            data = connections.associated_data(connection.user_id, connection.instance_id)
            fresh = _reencrypt(connection.token_ciphertext, connection.key_id, data, old, new)
            if fresh is None:
                already += 1
            else:
                connection.token_ciphertext, connection.key_id = fresh, new.key_id
                rotated += 1
        for record in await db.scalars(
            select(AIProviderRecord)
            .where(AIProviderRecord.api_key_ciphertext.is_not(None))
            .with_for_update()
        ):
            data = admin.associated_data(record.id)
            # Both are set here (query and check constraint); "or" only satisfies the types.
            ciphertext, key_id = record.api_key_ciphertext or b"", record.key_id or ""
            fresh = _reencrypt(ciphertext, key_id, data, old, new)
            if fresh is None:
                already += 1
            else:
                record.api_key_ciphertext, record.key_id = fresh, new.key_id
                rotated += 1
    except DecryptionError:
        await db.rollback()
        raise RotationError from None
    await record_event(
        db,
        action="secret_key.rotate",
        outcome=Outcome.SUCCESS,
        details={"count": rotated},
    )
    await db.commit()
    return RotationResult(rotated=rotated, already_new=already)
