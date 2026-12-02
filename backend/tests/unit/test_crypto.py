"""Encryption of external credentials (ADR-0005, #26)."""

import base64
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from digarta.core.crypto import (
    KEY_BYTES,
    DecryptionError,
    SecretBox,
    SecretKeyError,
    generate_key,
    load_secret_box,
    read_key_file,
)

AAD = b"digarta:paperless_connection:user:instance"


def _box(seed: int = 1) -> SecretBox:
    return SecretBox(bytes([seed]) * KEY_BYTES)


@given(st.text(max_size=300))
def test_round_trip(secret: str) -> None:
    box = _box()
    ciphertext = box.encrypt(secret, AAD)
    assert box.decrypt(ciphertext, box.key_id, AAD) == secret


def test_nonce_is_random() -> None:
    box = _box()
    assert box.encrypt("same", AAD) != box.encrypt("same", AAD)


def test_key_id_is_short_and_stable() -> None:
    assert _box().key_id == _box().key_id
    assert _box().key_id != _box(2).key_id
    assert len(_box().key_id) == 8


@pytest.mark.parametrize(
    "tamper",
    [
        lambda c, k, a: (c, _box(2).key_id, a),  # other key ID
        lambda c, k, a: (c, k, a + b"x"),  # copied to another row
        lambda c, k, a: (c[:-1] + bytes([c[-1] ^ 1]), k, a),  # changed byte
        lambda c, k, a: (c[:12], k, a),  # only the nonce
    ],
)
def test_rejects_changed_values(tamper: object) -> None:
    box = _box()
    ciphertext = box.encrypt("token", AAD)
    args = tamper(ciphertext, box.key_id, AAD)  # type: ignore[operator]
    with pytest.raises(DecryptionError):
        box.decrypt(*args)


def test_rejects_other_key_with_same_id() -> None:
    ciphertext = _box().encrypt("token", AAD)
    other = _box(2)
    with pytest.raises(DecryptionError):
        other.decrypt(ciphertext, other.key_id, AAD)


def test_key_must_have_32_bytes() -> None:
    with pytest.raises(SecretKeyError):
        SecretBox(b"short")


def test_repr_hides_the_key() -> None:
    assert "\\x01" not in repr(_box())


def test_generated_key_file_works(tmp_path: Path) -> None:
    path = tmp_path / "digarta.key"
    path.write_text(generate_key() + "\n")
    box = read_key_file(path)
    assert box.decrypt(box.encrypt("x", AAD), box.key_id, AAD) == "x"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"not base64!", "does not contain Base64"),
        (base64.b64encode(b"x" * 16), "must be 32 bytes"),
        (b"A" * 2000, "too large"),
    ],
)
def test_bad_key_files(tmp_path: Path, content: bytes, message: str) -> None:
    path = tmp_path / "digarta.key"
    path.write_bytes(content)
    with pytest.raises(SecretKeyError, match=message):
        read_key_file(path)


def test_missing_key_file(tmp_path: Path) -> None:
    with pytest.raises(SecretKeyError, match="cannot read"):
        read_key_file(tmp_path / "missing.key")


def test_no_key_file_configured() -> None:
    assert load_secret_box(None) is None
