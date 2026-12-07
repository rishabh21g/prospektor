"""Winding down the searches of an organisation that is being deleted.

`DELETE /org` and `DELETE /account` share it: cancel inside the transaction that soft-deletes the
org, announce once it has committed.
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.interfaces.api_v2 import seams
from prospektor.workers.dispatch import gather_bounded
from prospektor.workers.submit import CancelRequest, cancel_org_searches

logger = logging.getLogger(__name__)
ANNOUNCE_CONCURRENCY = 8

# The org, the search, and what was asked of it.
Cancelled = tuple[str, str, CancelRequest]


async def cancel_open(db: AsyncSession, org_id: str) -> list[Cancelled]:
    """Cancel the org's queued and running searches, results not kept. The transaction is scoped to the org."""
    return [(org_id, search_id, request) for search_id, request in await cancel_org_searches(db, org_id)]


async def announce_cancelled(announce: seams.Announce, cancelled: list[Cancelled]) -> None:
    """Tell the running tasks, a few at a time. After the commit nothing may fail the request."""

    async def tell(org_id: str, search_id: str, request: CancelRequest) -> None:
        try:
            await announce(org_id, search_id, request)
        except Exception:
            # The reaper winds down a search nobody told.
            logger.warning("The cancel announcement for %s failed; the scheduler repairs it", search_id, exc_info=True)

    await gather_bounded((tell(*one) for one in cancelled), limit=ANNOUNCE_CONCURRENCY)
