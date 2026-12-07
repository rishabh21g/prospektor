"""Random secrets and their stored form. 256 random bits need only a fast hash."""

import hashlib
import secrets

KEY_PREFIX = "pk_live_"
HINT_CHARS = 12


def new_secret() -> str:
    """A session token or a one-time link secret: 43 base64url characters."""
    return secrets.token_urlsafe(32)


def digest(secret: str) -> bytes:
    """What `sessions.token_hash` and `auth_tokens.token_hash` store."""
    return hashlib.sha256(secret.encode()).digest()


def new_api_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def key_hash(secret: str) -> str:
    """SHA-256 hex, exactly as v1's `hash_key`, so imported keys keep working."""
    return hashlib.sha256(secret.encode()).hexdigest()


def email_digest(email: str) -> str:
    """An address as it may appear in an audit row or a throttle key."""
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()
