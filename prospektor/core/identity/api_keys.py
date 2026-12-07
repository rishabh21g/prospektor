"""`api_keys`: `pk_live_` + 256 random bits, stored as SHA-256 hex exactly as v1 stored it."""

from datetime import datetime
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.identity import orgs
from prospektor.core.identity.errors import Invalid, NotFound
from prospektor.core.identity.models import ApiKey
from prospektor.core.identity.secrets_ import HINT_CHARS, KEY_PREFIX, key_hash, new_api_key

MAX_ACTIVE = 20
MAX_TOKEN_CHARS = 200
TOUCH_SECONDS = 60
SCOPES = ("read", "write", "enrich")
DEFAULT_SCOPES = ("read", "write")

_VIEW = "id, hint, label, scopes, created_by, created_at, last_used_at, expires_at, revoked_at"

_INSERT = text(f"""
INSERT INTO api_keys (id, org_id, hash, hint, label, scopes, created_by, expires_at)
VALUES (:id, :org_id, :hash, :hint, :label, CAST(:scopes AS text[]), :created_by, CAST(:expires_at AS timestamptz))
RETURNING {_VIEW}
""")
_ACTIVE = text("""
SELECT count(*) FROM api_keys
 WHERE org_id = :org_id AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now())
""")
_LIST = text(f"""
SELECT {_VIEW} FROM api_keys
 WHERE org_id = :org_id AND (:include_revoked OR revoked_at IS NULL)
 ORDER BY created_at DESC, id
""")
_RELABEL = text(f"UPDATE api_keys SET label = :label WHERE id = :id AND org_id = :org_id RETURNING {_VIEW}")
_REVOKE = text("""
UPDATE api_keys SET revoked_at = now(), revoked_by = :by
 WHERE id = :id AND (CAST(:org_id AS text) IS NULL OR org_id = :org_id) AND revoked_at IS NULL
RETURNING org_id
""")
# A key of a deleted org is dead whether or not the delete got as far as revoking it.
_AUTHENTICATE = text("""
SELECT k.id, k.org_id, k.scopes,
       k.last_used_at IS NULL OR k.last_used_at < now() - :touch * interval '1 second' AS touch_due
  FROM api_keys k JOIN orgs o ON o.id = k.org_id AND o.deleted_at IS NULL
 WHERE k.hash = :hash AND k.revoked_at IS NULL AND (k.expires_at IS NULL OR k.expires_at > now())
""")
_TOUCH = text("""
UPDATE api_keys SET last_used_at = now()
 WHERE id = :id AND (last_used_at IS NULL OR last_used_at < now() - :touch * interval '1 second')
""")


async def create(
    db: AsyncSession,
    org_id: str,
    *,
    label: str = "",
    scopes: tuple[str, ...] | list[str] = DEFAULT_SCOPES,
    expires_at: datetime | None = None,
    created_by: str | None = None,
) -> tuple[ApiKey, str]:
    """Insert a key and return it with its secret, which is shown once and stored nowhere.

    The count is read under the org lock, so concurrent creates cannot pass 20 active keys.
    """
    await orgs.lock(db, org_id)
    if (await db.execute(_ACTIVE, {"org_id": org_id})).scalar_one() >= MAX_ACTIVE:
        raise Invalid("label", f"an organisation can have {MAX_ACTIVE} active keys; revoke one first")
    secret = new_api_key()
    row = (
        await db.execute(
            _INSERT,
            {
                "id": ids.new_id("key"),
                "org_id": org_id,
                "hash": key_hash(secret),
                "hint": secret[:HINT_CHARS],
                "label": label,
                "scopes": sorted(set(scopes), key=SCOPES.index),
                "created_by": created_by,
                "expires_at": expires_at,
            },
        )
    ).one()
    return ApiKey.model_validate(row), secret


async def listing(db: AsyncSession, org_id: str, *, include_revoked: bool = False) -> list[ApiKey]:
    rows = await db.execute(_LIST, {"org_id": org_id, "include_revoked": include_revoked})
    return [ApiKey.model_validate(row) for row in rows]


async def relabel(db: AsyncSession, org_id: str, key_id: str, label: str) -> ApiKey:
    row = (await db.execute(_RELABEL, {"id": key_id, "org_id": org_id, "label": label})).one_or_none()
    if row is None:
        raise NotFound()
    return ApiKey.model_validate(row)


async def revoke(db: AsyncSession, org_id: str | None, key_id: str, by: str | None) -> str:
    """Revoke an active key and return its org. `org_id` None is the operator, who names any key."""
    row = (await db.execute(_REVOKE, {"id": key_id, "org_id": org_id, "by": by})).one_or_none()
    if row is None:
        raise NotFound()
    return row.org_id


def looks_like_key(token: str) -> bool:
    return token.startswith(KEY_PREFIX) and len(token) <= MAX_TOKEN_CHARS


async def authenticate(db: AsyncSession, token: str) -> Row[Any] | None:
    """The live key behind `token` (`id`, `org_id`, `scopes`); `last_used_at` moves at most once a minute."""
    if not looks_like_key(token):
        return None
    row = (await db.execute(_AUTHENTICATE, {"hash": key_hash(token), "touch": TOUCH_SECONDS})).one_or_none()
    if row is not None and row.touch_due:
        await db.execute(_TOUCH, {"id": row.id, "touch": TOUCH_SECONDS})
    return row
