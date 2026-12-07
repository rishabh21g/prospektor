"""The credentials key ring: round trip, row binding, rotation, tamper."""

import base64
import os

import pytest

from prospektor.core.crypto import (
    NONCE_BYTES,
    DecryptError,
    KeyRing,
    KeyRingError,
    Sealed,
    generate_key,
    row_binding,
)

BINDING = row_binding("conn_1", "org_1", "hubspot")


def ring(*ids: str) -> tuple[KeyRing, str]:
    value = ",".join(f"{key_id}:{generate_key()}" for key_id in ids)
    return KeyRing.parse(value), value


def test_round_trip_names_the_primary_key_and_uses_a_fresh_nonce() -> None:
    keys, _ = ring("k1")
    first = keys.encrypt(b"secret-token", BINDING)
    second = keys.encrypt(b"secret-token", BINDING)

    assert first.key_id == "k1"
    assert keys.decrypt(first, BINDING) == b"secret-token"
    assert first.blob != second.blob
    assert first.blob[:NONCE_BYTES] != second.blob[:NONCE_BYTES]
    assert b"secret-token" not in first.blob


def test_a_ciphertext_copied_to_another_row_fails() -> None:
    keys, _ = ring("k1")
    sealed = keys.encrypt(b"secret", BINDING)

    for other in (
        row_binding("conn_2", "org_1", "hubspot"),
        row_binding("conn_1", "org_2", "hubspot"),
        row_binding("conn_1", "org_1", "apollo"),
    ):
        with pytest.raises(DecryptError):
            keys.decrypt(sealed, other)


def test_rotation_new_key_encrypts_old_key_still_decrypts() -> None:
    old, old_value = ring("k1")
    sealed = old.encrypt(b"secret", BINDING)

    rotated = KeyRing.parse(f"k2:{generate_key()},{old_value}")
    assert rotated.primary_id == "k2"
    assert rotated.key_ids == ("k2", "k1")
    assert rotated.decrypt(sealed, BINDING) == b"secret"
    assert rotated.needs_reencrypt(sealed)

    moved = rotated.reencrypt(sealed, BINDING)
    assert moved.key_id == "k2"
    assert not rotated.needs_reencrypt(moved)
    assert rotated.decrypt(moved, BINDING) == b"secret"
    # Once nothing uses k1 it leaves the variable, and the old value is unreadable.
    with pytest.raises(DecryptError, match="No key 'k1'"):
        KeyRing([("k2", os.urandom(32))]).decrypt(sealed, BINDING)


def test_wrong_key_under_the_same_id_fails() -> None:
    keys, _ = ring("k1")
    sealed = keys.encrypt(b"secret", BINDING)
    impostor, _ = ring("k1")

    with pytest.raises(DecryptError):
        impostor.decrypt(sealed, BINDING)


@pytest.mark.parametrize("position", [0, NONCE_BYTES, -1])
def test_a_tampered_value_fails(position: int) -> None:
    keys, _ = ring("k1")
    sealed = keys.encrypt(b"secret", BINDING)
    blob = bytearray(sealed.blob)
    blob[position] ^= 1

    with pytest.raises(DecryptError):
        keys.decrypt(Sealed("k1", bytes(blob)), BINDING)
    with pytest.raises(DecryptError, match="too short"):
        keys.decrypt(Sealed("k1", sealed.blob[:10]), BINDING)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "k1",
        "k1:not base64!",
        f"k1:{base64.b64encode(b'short').decode()}",
        f":{generate_key()}",
    ],
)
def test_a_malformed_ring_is_refused(value: str) -> None:
    with pytest.raises(KeyRingError):
        KeyRing.parse(value)


def test_a_repeated_key_id_is_refused_and_errors_carry_no_key_material() -> None:
    key = generate_key()
    with pytest.raises(KeyRingError) as raised:
        KeyRing.parse(f"k1:{key},k1:{key}")
    assert key not in str(raised.value)


def test_url_safe_base64_keys_are_accepted() -> None:
    raw = bytes(range(224, 256))
    keys = KeyRing.parse(f"k1:{base64.urlsafe_b64encode(raw).decode().rstrip('=')}")
    assert keys.decrypt(KeyRing([("k1", raw)]).encrypt(b"x", b""), b"") == b"x"
