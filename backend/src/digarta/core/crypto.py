"""Encryption of external credentials (ADR-0005).

AES-256-GCM with a random 96-bit nonce per value. The associated data binds a ciphertext to
the row it belongs to, so a value copied into another row cannot be decrypted. The master key
comes from a file outside the database (``DIGARTA_SECRET_KEY_FILE``): 32 random bytes,
Base64-encoded. A short key ID is stored with every ciphertext so the key can be rotated later.
"""

import base64
import binascii
import hashlib
import os
import secrets
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES: Final = 32
NONCE_BYTES: Final = 12
KEY_ID_LENGTH: Final = 8
# A Base64 key is 44 characters; anything much larger is not a key file.
_MAX_KEY_FILE_BYTES: Final = 1024


class SecretKeyError(Exception):
    """The configured key file is missing, unreadable or malformed."""


class DecryptionError(Exception):
    """The value was encrypted with another key, belongs to another row or was changed."""


def generate_key() -> str:
    """A new random master key in the key file format."""
    return base64.b64encode(secrets.token_bytes(KEY_BYTES)).decode("ascii")


@dataclass(frozen=True)
class SecretBox:
    """Encrypts and decrypts small secrets with the master key."""

    key: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.key) != KEY_BYTES:
            msg = f"the key must be {KEY_BYTES} bytes"
            raise SecretKeyError(msg)

    @property
    def key_id(self) -> str:
        return hashlib.sha256(self.key).hexdigest()[:KEY_ID_LENGTH]

    def encrypt(self, plaintext: str, associated_data: bytes) -> bytes:
        nonce = os.urandom(NONCE_BYTES)
        return nonce + AESGCM(self.key).encrypt(nonce, plaintext.encode(), associated_data)

    def decrypt(self, ciphertext: bytes, key_id: str, associated_data: bytes) -> str:
        if key_id != self.key_id or len(ciphertext) <= NONCE_BYTES:
            raise DecryptionError
        nonce, body = ciphertext[:NONCE_BYTES], ciphertext[NONCE_BYTES:]
        try:
            return AESGCM(self.key).decrypt(nonce, body, associated_data).decode()
        except InvalidTag, UnicodeDecodeError:
            raise DecryptionError from None


def read_key_file(path: Path) -> SecretBox:
    try:
        with path.open("rb") as handle:
            raw = handle.read(_MAX_KEY_FILE_BYTES + 1)
    except OSError as exc:
        msg = f"cannot read the key file {path}: {exc.strerror or exc}"
        raise SecretKeyError(msg) from None
    if len(raw) > _MAX_KEY_FILE_BYTES:
        msg = f"the key file {path} is too large"
        raise SecretKeyError(msg)
    try:
        key = base64.b64decode(raw.strip(), validate=True)
    except binascii.Error:
        msg = f"the key file {path} does not contain Base64 (create one with digarta generate-key)"
        raise SecretKeyError(msg) from None
    if len(key) != KEY_BYTES:
        msg = f"the key in {path} must be {KEY_BYTES} bytes (create one with digarta generate-key)"
        raise SecretKeyError(msg)
    return SecretBox(key)


@lru_cache(maxsize=4)
def load_secret_box(path: Path | None) -> SecretBox | None:
    """The process-wide key, or ``None`` when no key file is configured."""
    return None if path is None else read_key_file(path)
