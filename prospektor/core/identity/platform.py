"""What a platform admin reads across organisations: users, organisations, their members.

Only account tables, which carry no tenant policy, so the API's role reads them with no organisation
set. `search_count` is the exception: `searches` is a tenant table, read one organisation at a time
in a transaction scoped to it.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

Position = tuple[datetime, str]

_USER = """
SELECT u.id, u.email, u.name, u.created_at, u.last_login_at,
       u.email_verified_at IS NOT NULL AS email_verified, u.disabled_at IS NOT NULL AS disabled
  FROM users u
"""
# Newest first. `position` finds the text as typed: `%` and `_` in an address are not wildcards.
_USERS = text(
    _USER
    + """
 WHERE (CAST(:q AS text) IS NULL OR position(lower(CAST(:q AS text)) IN lower(CAST(u.email AS text))) > 0)
   AND (CAST(:after_at AS timestamptz) IS NULL
        OR (u.created_at, u.id) < (CAST(:after_at AS timestamptz), CAST(:after_id AS text)))
 ORDER BY u.created_at DESC, u.id DESC
 LIMIT :limit
"""
)
_ONE_USER = text(_USER + " WHERE u.id = :id")

_MEMBERSHIPS = text("""
SELECT m.user_id, m.org_id, o.name AS org_name, m.role
  FROM memberships m JOIN orgs o ON o.id = m.org_id AND o.deleted_at IS NULL
 WHERE m.user_id = ANY(CAST(:users AS text[]))
 ORDER BY m.created_at, m.org_id
""")

_ORG = """
SELECT o.id, o.name, o.country, o.created_at, o.credit_balance, o.credit_reserved,
       (SELECT count(*) FROM memberships m WHERE m.org_id = o.id) AS members
  FROM orgs o
 WHERE o.deleted_at IS NULL
"""
_ORGS = text(
    _ORG
    + """
   AND (CAST(:q AS text) IS NULL OR o.id = CAST(:q AS text)
        OR position(lower(CAST(:q AS text)) IN lower(o.name)) > 0)
   AND (CAST(:after_at AS timestamptz) IS NULL
        OR (o.created_at, o.id) < (CAST(:after_at AS timestamptz), CAST(:after_id AS text)))
 ORDER BY o.created_at DESC, o.id DESC
 LIMIT :limit
"""
)
_ONE_ORG = text(_ORG + " AND o.id = :id")

_SEARCH_COUNT = text("SELECT count(*) FROM searches WHERE org_id = :org_id")


def _page(q: str | None, after: Position | None, limit: int) -> dict[str, Any]:
    after_at, after_id = after or (None, None)
    return {"q": (q or "").strip() or None, "after_at": after_at, "after_id": after_id, "limit": limit}


async def users_page(db: AsyncSession, *, q: str | None, after: Position | None, limit: int) -> list[Row[Any]]:
    """Users whose email contains `q`. `after` is `(created_at, id)` of the last row already seen."""
    return list((await db.execute(_USERS, _page(q, after, limit))).all())


async def user(db: AsyncSession, user_id: str) -> Row[Any] | None:
    return (await db.execute(_ONE_USER, {"id": user_id})).one_or_none()


async def memberships_of(db: AsyncSession, user_ids: Sequence[str]) -> dict[str, list[Row[Any]]]:
    """Each user's organisations and roles, oldest first, in one read for a whole page."""
    found: dict[str, list[Row[Any]]] = {user_id: [] for user_id in user_ids}
    if user_ids:
        for row in await db.execute(_MEMBERSHIPS, {"users": list(user_ids)}):
            found[row.user_id].append(row)
    return found


async def orgs_page(db: AsyncSession, *, q: str | None, after: Position | None, limit: int) -> list[Row[Any]]:
    """Live organisations whose name contains `q`, or whose id is `q`, with their running totals."""
    return list((await db.execute(_ORGS, _page(q, after, limit))).all())


async def org(db: AsyncSession, org_id: str) -> Row[Any] | None:
    return (await db.execute(_ONE_ORG, {"id": org_id})).one_or_none()


async def search_count(db: AsyncSession, org_id: str) -> int:
    """Row-level security answers 0 unless the transaction is scoped to `org_id` (`set_org`)."""
    return int((await db.execute(_SEARCH_COUNT, {"org_id": org_id})).scalar() or 0)
