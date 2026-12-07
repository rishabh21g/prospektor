"""Delete what a soft-deleted organisation still holds, 30 days on.

The scheduler's `org.purge` job runs this as `prospektor_admin`. Every statement names the one org
it is purging. Kept, with the org id only: `credit_ledger` and `audit_log`. The shared caches are
not touched. Work is in batches, each in its own transaction under the org's row lock, so a run
that is cut short loses one batch and the next run goes on from there; a second run at the same
moment finds the row locked and leaves the org alone.
"""

import asyncio
from dataclasses import dataclass, replace
from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.core.audit import Actor, audit
from prospektor.core.identity.orgs import PURGE_AFTER

PURGED = "org.purged"
LEAD_BATCH = 5_000
SEARCH_BATCH = 200
# Between batches, so the tables the API is reading are never held for long.
PAUSE_S = 0.05

# A search still open is the reaper's to end first: its tasks may be writing.
_SETTLED = """
o.deleted_at <= now() - CAST(:after AS interval)
   AND NOT EXISTS (SELECT 1 FROM searches s
                    WHERE s.org_id = o.id AND s.status IN ('queued','running','cancelling'))
"""
_DUE = text(f"SELECT o.id FROM orgs o WHERE {_SETTLED} ORDER BY o.deleted_at, o.id LIMIT :limit")
_CLAIM = text(f"SELECT o.id FROM orgs o WHERE o.id = :org_id AND {_SETTLED} FOR UPDATE OF o SKIP LOCKED")

# Contacts, sources and list memberships go with their lead; events and tasks with their search.
_DELETE_LEADS = text("""
DELETE FROM leads
 WHERE org_id = :org_id
   AND id IN (SELECT id FROM leads WHERE org_id = :org_id ORDER BY id LIMIT :batch)
""")
_DELETE_SEARCHES = text("""
DELETE FROM searches
 WHERE org_id = :org_id
   AND id IN (SELECT id FROM searches WHERE org_id = :org_id ORDER BY id LIMIT :batch)
""")
_DELETE_LISTS = text("DELETE FROM lists WHERE org_id = :org_id")
_DELETE_SUPPRESSION = text("DELETE FROM suppression_entries WHERE org_id = :org_id")
# Memberships, keys, invitations, usage, exports, sources, connections and their runs cascade from the row.
_DELETE_ORG = text("DELETE FROM orgs WHERE id = :org_id AND deleted_at IS NOT NULL")

# Tables whose org reference does not cascade, and that the statements above empty before the org goes.
DELETED_FIRST = frozenset(
    {"leads", "lead_contacts", "lead_sources", "list_leads", "lists"}
    | {"searches", "search_events", "search_tasks", "suppression_entries"}
)
# Rows that outlive the org, by its id alone.
KEPT = frozenset({"credit_ledger", "audit_log"})


@dataclass(frozen=True)
class Purged:
    """What one purge removed. `done` is False when the org was not due, or another run holds it."""

    done: bool = False
    leads: int = 0
    searches: int = 0
    lists: int = 0
    suppression_entries: int = 0


async def due(session: AsyncSession, *, after: timedelta = PURGE_AFTER, limit: int = 20) -> list[str]:
    """Orgs soft-deleted `after` ago or more, oldest first, with no search still open."""
    return list((await session.execute(_DUE, {"after": after, "limit": limit})).scalars())


async def _step(
    session: AsyncSession, org_id: str, so_far: Purged, *, after: timedelta, lead_batch: int, search_batch: int
) -> Purged | None:
    """One batch, in the caller's transaction. None when the org is not this run's to purge."""
    scope = {"org_id": org_id}
    if (await session.execute(_CLAIM, scope | {"after": after})).first() is None:
        return None
    leads = (await session.execute(_DELETE_LEADS, scope | {"batch": lead_batch})).rowcount
    total = replace(so_far, leads=so_far.leads + leads)
    if leads >= lead_batch:
        return total
    searches = (await session.execute(_DELETE_SEARCHES, scope | {"batch": search_batch})).rowcount
    total = replace(total, searches=total.searches + searches)
    if searches >= search_batch:
        return total
    lists = (await session.execute(_DELETE_LISTS, scope)).rowcount
    suppressed = (await session.execute(_DELETE_SUPPRESSION, scope)).rowcount
    total = replace(total, done=True, lists=lists, suppression_entries=suppressed)
    meta = {"leads": total.leads, "searches": total.searches, "lists": lists, "suppression_entries": suppressed}
    await audit(session, Actor(actor_type="system", org_id=org_id), PURGED, target_type="org", target_id=org_id, meta=meta)
    await session.execute(_DELETE_ORG, scope)
    return total


async def purge(
    sessions: async_sessionmaker[AsyncSession],
    org_id: str,
    *,
    after: timedelta = PURGE_AFTER,
    lead_batch: int = LEAD_BATCH,
    search_batch: int = SEARCH_BATCH,
    pause_s: float = PAUSE_S,
) -> Purged:
    """Purge one org that is due, batch by batch. Safe to repeat and to run twice at once.

    The last batch writes one `audit_log` row with the counts and deletes the org row.
    """
    total = Purged()
    while True:
        async with sessions() as session, session.begin():
            step = await _step(session, org_id, total, after=after, lead_batch=lead_batch, search_batch=search_batch)
        if step is None or step.done:
            return step or total
        total = step
        await asyncio.sleep(pause_s)
