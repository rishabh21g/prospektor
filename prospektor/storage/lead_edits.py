"""The lead actions of the API: delete, list membership and suppression, for a set of ids.

Each function writes in the caller's transaction, names the org in every statement, and returns how
many rows it really changed, so a repeat is a no-op that reports 0.
"""

from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.storage import suppression_store
from prospektor.storage.suppression_store import NewEntry

# The list rows are locked in id order, so two actions on the same lists cannot deadlock.
_LOCK_LISTS = text("""
SELECT id FROM lists
 WHERE org_id = :org_id AND id IN (
       SELECT list_id FROM list_leads WHERE org_id = :org_id AND lead_id = ANY(:lead_ids))
 ORDER BY id FOR UPDATE
""")
_LOCK_LIST = text("SELECT id FROM lists WHERE id = :list_id AND org_id = :org_id AND archived_at IS NULL FOR UPDATE")

_LEAVE_LISTS = text("""
WITH gone AS (
    DELETE FROM list_leads WHERE org_id = :org_id AND lead_id = ANY(:lead_ids) RETURNING list_id
), per_list AS (SELECT list_id, count(*) AS leads FROM gone GROUP BY list_id)
UPDATE lists SET lead_count = greatest(lead_count - per_list.leads, 0), updated_at = now()
  FROM per_list WHERE lists.id = per_list.list_id AND lists.org_id = :org_id
""")

_DELETE = text("""
WITH gone AS (
    DELETE FROM leads WHERE org_id = :org_id AND id = ANY(:lead_ids) RETURNING search_id
), per_search AS (SELECT search_id, count(*) AS leads FROM gone GROUP BY search_id),
counted AS (
    UPDATE searches SET lead_count = greatest(lead_count - per_search.leads, 0)
      FROM per_search WHERE searches.id = per_search.search_id AND searches.org_id = :org_id
)
SELECT coalesce(sum(leads), 0) FROM per_search
""")

_ADD = text("""
WITH added AS (
    INSERT INTO list_leads (list_id, lead_id, org_id, added_by_user_id)
    SELECT :list_id, l.id, :org_id, :user_id FROM leads l
     WHERE l.org_id = :org_id AND l.id = ANY(:lead_ids)
    ON CONFLICT DO NOTHING RETURNING lead_id
), counted AS (
    UPDATE lists SET lead_count = lead_count + (SELECT count(*) FROM added), updated_at = now()
     WHERE id = :list_id AND org_id = :org_id
)
SELECT count(*) FROM added
""")

_REMOVE = text("""
WITH gone AS (
    DELETE FROM list_leads WHERE list_id = :list_id AND org_id = :org_id AND lead_id = ANY(:lead_ids)
    RETURNING lead_id
), counted AS (
    UPDATE lists SET lead_count = greatest(lead_count - (SELECT count(*) FROM gone), 0), updated_at = now()
     WHERE id = :list_id AND org_id = :org_id
)
SELECT count(*) FROM gone
""")

_TARGETS = text("""
SELECT l.id, l.domain,
       (SELECT array_agg(DISTINCT c.value) FROM lead_contacts c
         WHERE c.lead_id = l.id AND c.org_id = :org_id AND c.kind = 'email') AS emails
  FROM leads l WHERE l.org_id = :org_id AND l.id = ANY(:lead_ids)
""")

async def lock_list(session: AsyncSession, org_id: str, list_id: str) -> bool:
    """The list's row lock, held to the end of the transaction. False: no such list in this org."""
    return (await session.execute(_LOCK_LIST, {"list_id": list_id, "org_id": org_id})).first() is not None


async def delete(session: AsyncSession, org_id: str, lead_ids: Sequence[str]) -> int:
    """Delete leads with their contacts and sources; their lists' and searches' counts follow."""
    scope = {"org_id": org_id, "lead_ids": list(lead_ids)}
    await session.execute(_LOCK_LISTS, scope)
    await session.execute(_LEAVE_LISTS, scope)
    return int((await session.execute(_DELETE, scope)).scalar_one())


async def add_to_list(
    session: AsyncSession, org_id: str, list_id: str, lead_ids: Sequence[str], user_id: str | None
) -> int:
    """The caller holds `lock_list`. Adding a lead twice adds nothing."""
    asked = {"org_id": org_id, "list_id": list_id, "lead_ids": list(lead_ids), "user_id": user_id}
    return int((await session.execute(_ADD, asked)).scalar_one())


async def remove_from_list(session: AsyncSession, org_id: str, list_id: str, lead_ids: Sequence[str]) -> int:
    asked = {"org_id": org_id, "list_id": list_id, "lead_ids": list(lead_ids)}
    return int((await session.execute(_REMOVE, asked)).scalar_one())


def _parsed(values: Sequence[str]) -> list[tuple[str, bytes]]:
    found = []
    for value in values:
        try:
            found.append(suppression_store.parse(value))
        except ValueError:
            continue
    return found


def _entries(domain: str | None, emails: Sequence[str] | None) -> list[tuple[str, bytes]]:
    """A lead's own domain; its emails when it has none, or when the domain cannot be suppressed as a whole."""
    return (_parsed([domain]) if domain else []) or _parsed(emails or [])


async def suppress(
    session: AsyncSession, org_id: str, lead_ids: Sequence[str], *, reason: str | None, user_id: str | None
) -> int:
    """Add each lead's domain, or its emails, to the org's list. Returns the entries that were new."""
    targets = await session.execute(_TARGETS, {"org_id": org_id, "lead_ids": list(lead_ids)})
    entries = [
        NewEntry(kind=kind, value_hash=hashed, reason=reason, source_ref=row.id)
        for row in targets
        for kind, hashed in _entries(row.domain, row.emails)
    ]
    return await suppression_store.add_entries(session, org_id, entries, source="lead_action", user_id=user_id)
