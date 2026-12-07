"""Credential encryption: a key ring from the environment and AES-256-GCM.

Pure: no I/O. The first key of the ring encrypts, every key decrypts, and each value carries its
key's id so a rotation can tell which values still need re-encrypting.
"""

import base64
import binascii
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
_AAD_SEPARATOR = b"\x1f"


class KeyRingError(ValueError):
    """`PROSPEKTOR_CREDENTIALS_KEYS` is missing or malformed. The message never contains key material."""


class DecryptError(Exception):
    """Unknown key id, wrong key, a tampered value, or a value moved to another row."""


@dataclass(frozen=True)
class Sealed:
    """What is stored: `nonce ‖ ciphertext ‖ tag` and the id of the key that made it."""

    key_id: str
    blob: bytes


def row_binding(connection_id: str, org_id: str, provider: str) -> bytes:
    """The authenticated data of a `connections` row: a ciphertext copied to another row fails."""
    return _AAD_SEPARATOR.join(part.encode() for part in (connection_id, org_id, provider))


class KeyRing:
    def __init__(self, keys: list[tuple[str, bytes]]):
        if not keys:
            raise KeyRingError("The key ring is empty.")
        self._keys: dict[str, AESGCM] = {}
        for key_id, key in keys:
            if not key_id or key_id in self._keys:
                raise KeyRingError(f"Key id {key_id!r} is empty or repeated.")
            if len(key) != KEY_BYTES:
                raise KeyRingError(f"Key {key_id!r} is not {KEY_BYTES} bytes.")
            self._keys[key_id] = AESGCM(key)
        self.primary_id = keys[0][0]

    @classmethod
    def parse(cls, value: str) -> "KeyRing":
        """`k2:<base64 32 bytes>,k1:<base64 32 bytes>`; the first entry encrypts."""
        keys = []
        for entry in filter(None, (part.strip() for part in value.split(","))):
            key_id, separator, encoded = entry.partition(":")
            if not separator:
                raise KeyRingError("Each key ring entry is `<id>:<base64 key>`.")
            keys.append((key_id.strip(), _decode_key(key_id, encoded.strip())))
        return cls(keys)

    @property
    def key_ids(self) -> tuple[str, ...]:
        return tuple(self._keys)

    def encrypt(self, plaintext: bytes, binding: bytes) -> Sealed:
        nonce = os.urandom(NONCE_BYTES)
        return Sealed(self.primary_id, nonce + self._keys[self.primary_id].encrypt(nonce, plaintext, binding))

    def decrypt(self, sealed: Sealed, binding: bytes) -> bytes:
        cipher = self._keys.get(sealed.key_id)
        if cipher is None:
            raise DecryptError(f"No key {sealed.key_id!r} in the key ring.")
        if len(sealed.blob) < NONCE_BYTES + TAG_BYTES:
            raise DecryptError("The stored value is too short.")
        try:
            return cipher.decrypt(sealed.blob[:NONCE_BYTES], sealed.blob[NONCE_BYTES:], binding)
        except InvalidTag:
            raise DecryptError("The stored value does not decrypt under its key and row.") from None

    def needs_reencrypt(self, sealed: Sealed) -> bool:
        return sealed.key_id != self.primary_id

    def reencrypt(self, sealed: Sealed, binding: bytes) -> Sealed:
        """The same secret under the primary key: one step of `prospektor-admin secrets reencrypt`."""
        return self.encrypt(self.decrypt(sealed, binding), binding)


def generate_key() -> str:
    """A fresh key in the form the variable takes (without its id)."""
    return base64.b64encode(os.urandom(KEY_BYTES)).decode()


def _decode_key(key_id: str, encoded: str) -> bytes:
    padded = encoded + "=" * (-len(encoded) % 4)
    try:
        return base64.b64decode(padded, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise KeyRingError(f"Key {key_id!r} is not valid base64.") from None
