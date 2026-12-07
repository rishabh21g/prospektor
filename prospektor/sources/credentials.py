"""An org's own key for a live source, sealed into its `connections` row.

The same encryption as an integration's credentials (`PROSPEKTOR_CREDENTIALS_KEYS`). A key
is opened in memory for the length of a call; it is never logged, returned or put in a task.
"""

from sqlalchemy import Row

from prospektor.core.crypto import KeyRing, Sealed
from prospektor.integrations.connections import open_credentials, seal
from prospektor.integrations.provider import Credentials

HINT_CHARS = 4


def seal_key(ring: KeyRing, connection_id: str, org_id: str, source: str, key: str) -> Sealed:
    """Bound to the row: a ciphertext copied to another org's connection does not decrypt."""
    return seal(ring, connection_id, org_id, source, Credentials(api_key=key))


def open_key(ring: KeyRing, connection: Row) -> str:
    key = open_credentials(ring, connection).api_key
    if not key:
        raise ValueError("The connection holds no key.")
    return key


def hint_of(key: str) -> str:
    """All of the key that is ever shown again: its last four characters."""
    return key[-HINT_CHARS:] if len(key) > 2 * HINT_CHARS else ""
