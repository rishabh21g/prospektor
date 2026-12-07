"""`users`: creation, the sign-in bookkeeping and the lock."""

import re
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.identity.errors import EmailTaken, Invalid, NotFound
from prospektor.core.identity.models import User

LOCK_AFTER = 5
LOCK_BASE_SECONDS = 60
LOCK_CAP_SECONDS = 900
MAX_EMAIL = 254

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s.]+")

_VIEW = "id, email, name, email_verified_at IS NOT NULL AS email_verified, created_at"

# ON CONFLICT: of two sign-ups for one address the second waits for the first and then gets nothing.
_INSERT = text(f"""
INSERT INTO users (id, email, name, password_hash, email_verified_at)
VALUES (:id, :email, :name, :password_hash, CASE WHEN :verified THEN now() END)
ON CONFLICT (email) DO NOTHING
RETURNING {_VIEW}
""")

_GET = text(f"SELECT {_VIEW} FROM users WHERE id = :id")

_CREDENTIALS = text("""
SELECT id, email, password_hash, disabled_at IS NOT NULL AS disabled,
       coalesce(ceil(extract(epoch FROM locked_until - now())), 0)::integer AS locked_for
  FROM users WHERE email = :email
""")

_CREDENTIALS_BY_ID = text("""
SELECT id, email, password_hash, disabled_at IS NOT NULL AS disabled, 0 AS locked_for
  FROM users WHERE id = :id
""")

# The lock doubles with each failure past the threshold and never exceeds the cap.
_FAILED = text("""
UPDATE users
   SET failed_logins = failed_logins + 1,
       locked_until = CASE WHEN failed_logins + 1 >= :after
           THEN now() + least(:base * power(2, least(failed_logins + 1 - :after, 10)), :cap) * interval '1 second'
       END,
       updated_at = now()
 WHERE id = :id
RETURNING failed_logins, locked_until IS NOT NULL AS locked
""")

_SIGNED_IN = text("""
UPDATE users
   SET failed_logins = 0, locked_until = NULL, last_login_at = now(), updated_at = now(),
       password_hash = coalesce(CAST(:rehash AS text), password_hash)
 WHERE id = :id
""")

# Guarded by the hash that was verified: a change made meanwhile by another request is not overwritten.
_SET_PASSWORD = text("""
UPDATE users
   SET password_hash = :password_hash, password_changed_at = now(), failed_logins = 0, locked_until = NULL,
       updated_at = now()
 WHERE id = :id AND (CAST(:was AS text) IS NULL OR password_hash = :was)
RETURNING id
""")

_VERIFIED = text("""
UPDATE users SET email_verified_at = now(), updated_at = now()
 WHERE id = :id AND email_verified_at IS NULL
RETURNING id
""")

_RENAME = text(f"UPDATE users SET name = :name, updated_at = now() WHERE id = :id RETURNING {_VIEW}")
_DELETE = text("DELETE FROM users WHERE id = :id")
_DISABLE = text("""
UPDATE users SET disabled_at = now(), updated_at = now() WHERE id = :id AND disabled_at IS NULL RETURNING id
""")
_ENABLE = text("""
UPDATE users SET disabled_at = NULL, updated_at = now() WHERE id = :id AND disabled_at IS NOT NULL RETURNING id
""")
_LIST = text("""
SELECT u.id, u.email, u.name, u.created_at, u.last_login_at, u.disabled_at,
       u.email_verified_at IS NOT NULL AS email_verified,
       (SELECT count(*) FROM memberships m WHERE m.user_id = u.id) AS orgs
  FROM users u ORDER BY u.created_at, u.id
""")


def clean_email(email: str) -> str:
    """Trimmed and lower-cased. Raises Invalid for something that is not an address."""
    email = email.strip().lower()
    if len(email) > MAX_EMAIL or not _EMAIL.fullmatch(email):
        raise Invalid("email", "is not an email address")
    return email


async def create(db: AsyncSession, email: str, name: str, password_hash: str, *, verified: bool = False) -> User:
    row = (
        await db.execute(
            _INSERT,
            {"id": ids.new_id("usr"), "email": email, "name": name, "password_hash": password_hash, "verified": verified},
        )
    ).one_or_none()
    if row is None:
        raise EmailTaken()
    return User.model_validate(row)


async def get(db: AsyncSession, user_id: str) -> User:
    row = (await db.execute(_GET, {"id": user_id})).one_or_none()
    if row is None:
        raise NotFound()
    return User.model_validate(row)


async def credentials(db: AsyncSession, email: str) -> Row[Any] | None:
    """What sign-in needs: the hash, and for how many more seconds the account is locked."""
    return (await db.execute(_CREDENTIALS, {"email": email})).one_or_none()


async def credentials_of(db: AsyncSession, user_id: str) -> Row[Any] | None:
    return (await db.execute(_CREDENTIALS_BY_ID, {"id": user_id})).one_or_none()


async def failed(db: AsyncSession, user_id: str) -> bool:
    """Count one failed sign-in in a single statement, so concurrent failures all count. True when now locked."""
    row = (
        await db.execute(
            _FAILED, {"id": user_id, "after": LOCK_AFTER, "base": LOCK_BASE_SECONDS, "cap": LOCK_CAP_SECONDS}
        )
    ).one()
    return bool(row.locked)


async def signed_in(db: AsyncSession, user_id: str, rehash: str | None = None) -> None:
    await db.execute(_SIGNED_IN, {"id": user_id, "rehash": rehash})


async def set_password(db: AsyncSession, user_id: str, password_hash: str, *, was: str | None = None) -> bool:
    """Store a new hash and clear the lock. False when `was` is no longer the stored hash."""
    row = await db.execute(_SET_PASSWORD, {"id": user_id, "password_hash": password_hash, "was": was})
    return row.first() is not None


async def mark_verified(db: AsyncSession, user_id: str) -> bool:
    """True only for the request that verified the address, so what follows happens once."""
    return (await db.execute(_VERIFIED, {"id": user_id})).first() is not None


async def rename(db: AsyncSession, user_id: str, name: str) -> User:
    return User.model_validate((await db.execute(_RENAME, {"id": user_id, "name": name})).one())


async def delete(db: AsyncSession, user_id: str) -> None:
    await db.execute(_DELETE, {"id": user_id})


async def disable(db: AsyncSession, user_id: str) -> bool:
    return (await db.execute(_DISABLE, {"id": user_id})).first() is not None


async def enable(db: AsyncSession, user_id: str) -> bool:
    return (await db.execute(_ENABLE, {"id": user_id})).first() is not None


async def everyone(db: AsyncSession) -> list[Row[Any]]:
    return list((await db.execute(_LIST)).all())
