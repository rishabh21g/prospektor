"""`auth_tokens`: single-use links for email verification, password reset and invitations.

Only the SHA-256 of the secret is stored. Using a token is one conditional UPDATE, so of any number
of concurrent uses exactly one gets the row; when the caller's transaction rolls back, so does the use.
"""

from datetime import timedelta
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.identity.errors import InvalidToken
from prospektor.core.identity.secrets_ import digest, new_secret

VERIFY_EMAIL = "verify_email"
RESET_PASSWORD = "reset_password"
INVITE = "invite"

VERIFY_TTL = timedelta(hours=48)
RESET_TTL = timedelta(hours=1)

_ISSUE = text("""
INSERT INTO auth_tokens (id, purpose, token_hash, user_id, org_id, email, role, created_by, expires_at)
VALUES (:id, :purpose, :token_hash, :user_id, :org_id, :email, :role, :created_by, now() + :ttl)
RETURNING id, email, role, created_by, created_at, expires_at
""")

_FIELDS = "id, purpose, user_id, org_id, email, role, created_by, created_at, expires_at"

_PEEK = text(f"""
SELECT {_FIELDS} FROM auth_tokens
 WHERE token_hash = :token_hash AND purpose = :purpose AND used_at IS NULL AND expires_at > now()
""")

_USE = text(f"""
UPDATE auth_tokens SET used_at = now()
 WHERE token_hash = :token_hash AND purpose = :purpose AND used_at IS NULL AND expires_at > now()
RETURNING {_FIELDS}
""")

_RETIRE = text("""
UPDATE auth_tokens SET used_at = now()
 WHERE user_id = :user_id AND purpose = :purpose AND used_at IS NULL
""")


async def issue(
    db: AsyncSession,
    purpose: str,
    email: str,
    ttl: timedelta,
    *,
    user_id: str | None = None,
    org_id: str | None = None,
    role: str | None = None,
    created_by: str | None = None,
) -> tuple[Row[Any], str]:
    """Insert a token and return its row and the secret, which exists nowhere else."""
    secret = new_secret()
    row = (
        await db.execute(
            _ISSUE,
            {
                "id": ids.new_id("tok"),
                "purpose": purpose,
                "token_hash": digest(secret),
                "user_id": user_id,
                "org_id": org_id,
                "email": email,
                "role": role,
                "created_by": created_by,
                "ttl": ttl,
            },
        )
    ).one()
    return row, secret


async def peek(db: AsyncSession, purpose: str, secret: str) -> Row[Any]:
    """The live token behind `secret`, left unused. Raises InvalidToken."""
    row = (await db.execute(_PEEK, {"token_hash": digest(secret), "purpose": purpose})).one_or_none()
    if row is None:
        raise InvalidToken()
    return row


async def use(db: AsyncSession, purpose: str, secret: str) -> Row[Any]:
    """Mark the token used and return it. Raises InvalidToken when unknown, used or expired."""
    row = (await db.execute(_USE, {"token_hash": digest(secret), "purpose": purpose})).one_or_none()
    if row is None:
        raise InvalidToken()
    return row


async def retire(db: AsyncSession, purpose: str, user_id: str) -> None:
    """Invalidate the user's unused tokens of this purpose: a new reset link replaces the old ones."""
    await db.execute(_RETIRE, {"user_id": user_id, "purpose": purpose})
