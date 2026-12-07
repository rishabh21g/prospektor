"""Requests to a customer-key source that is asked once per lead, held against its caps before they
are made.

A search's lead tasks run side by side, so a cap is kept by reserving: one short transaction takes
the requests a lead may need from the search's count and the month's, or takes nothing. What the
lead did not use is handed back. Call both in a transaction of their own, committed before the
provider is asked.
"""

from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.storage import source_usage

# One reservation at a time per org and source: the month's sum is read and added to under it.
_LOCK = text("SELECT pg_advisory_xact_lock(hashtext(:org_id || ':source_calls:' || :source))")
_TAKE = text("""
INSERT INTO search_source_calls (search_id, source, org_id, calls)
VALUES (:search_id, :source, :org_id, :calls)
ON CONFLICT (search_id, source) DO UPDATE
   SET calls = search_source_calls.calls + EXCLUDED.calls, updated_at = now()
 WHERE search_source_calls.calls + EXCLUDED.calls <= :cap
RETURNING calls
""")
_GIVE_BACK = text("""
UPDATE search_source_calls SET calls = greatest(calls - :calls, 0), updated_at = now()
 WHERE search_id = :search_id AND source = :source AND org_id = :org_id
""")
_SPENT = text("""
SELECT calls FROM search_source_calls WHERE search_id = :search_id AND source = :source AND org_id = :org_id
""")

SEARCH_CAP = "the search's cap on its requests is reached"
MONTH_CAP = "the organisation's cap on its requests for this month is reached"


async def reserve(
    session: AsyncSession,
    org_id: str,
    search_id: str,
    source: str,
    calls: int,
    *,
    search_cap: int,
    month_cap: int | None,
) -> str | None:
    """Take `calls` requests under both caps. None when taken; else which cap refused, and nothing is taken."""
    scope = {"org_id": org_id, "search_id": search_id, "source": source}
    await session.execute(_LOCK, scope)
    if month_cap is not None and await source_usage.month_calls(session, org_id, source) + calls > month_cap:
        return MONTH_CAP
    if calls > search_cap or (await session.execute(_TAKE, scope | {"calls": calls, "cap": search_cap})).first() is None:
        return SEARCH_CAP
    await source_usage.record_calls(session, org_id, source, calls, Decimal(0))
    return None


async def hand_back(session: AsyncSession, org_id: str, search_id: str, source: str, calls: int) -> None:
    """Return what a lead reserved and did not ask: the counts hold requests made, not requests allowed."""
    if calls <= 0:
        return
    await session.execute(_GIVE_BACK, {"org_id": org_id, "search_id": search_id, "source": source, "calls": calls})
    await source_usage.record_calls(session, org_id, source, -calls, Decimal(0))


async def spent(session: AsyncSession, org_id: str, search_id: str, source: str) -> int:
    found = await session.execute(_SPENT, {"org_id": org_id, "search_id": search_id, "source": source})
    return found.scalar_one_or_none() or 0
