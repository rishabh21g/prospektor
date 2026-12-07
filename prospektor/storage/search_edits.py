"""The API's own write to `searches`, beside submit and cancel (`prospektor/workers/submit.py`): the delete."""

from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids

_LOCK = text("SELECT status, created_at FROM searches WHERE id = :search_id AND org_id = :org_id FOR UPDATE")

# `list_leads` rows go with their leads; the lists' own counts must follow.
_LEAVE_LISTS = text("""
WITH gone AS (
    SELECT ll.list_id, count(*) AS leads
      FROM list_leads ll JOIN leads l ON l.id = ll.lead_id
     WHERE l.search_id = :search_id AND l.org_id = :org_id AND ll.org_id = :org_id
       AND l.id >= :low AND l.id < :high
     GROUP BY ll.list_id
)
UPDATE lists SET lead_count = greatest(lead_count - gone.leads, 0), updated_at = now()
  FROM gone WHERE lists.id = gone.list_id AND lists.org_id = :org_id
""")

_DELETE = text("DELETE FROM searches WHERE id = :search_id AND org_id = :org_id")

Deleted = Literal["deleted", "active"]
TERMINAL = ("done", "partial", "failed", "cancelled")


async def delete(session: AsyncSession, org_id: str, search_id: str) -> Deleted | None:
    """Delete an ended search with its events, tasks and leads. None: no such search in this org.

    The row lock keeps a cancel or a finalize from running beside the delete.
    """
    scope = {"search_id": search_id, "org_id": org_id}
    row = (await session.execute(_LOCK, scope)).one_or_none()
    if row is None:
        return None
    if row.status not in TERMINAL:
        return "active"
    low = ids.time_prefix("lead", row.created_at)
    await session.execute(_LEAVE_LISTS, scope | {"low": low, "high": low + "~"})
    await session.execute(_DELETE, scope)
    return "deleted"
