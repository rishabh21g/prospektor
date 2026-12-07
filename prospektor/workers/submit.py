"""Submitting and cancelling a search: what `api` does, and `prospektor-admin search` until it exists.

Each function writes in the caller's transaction and returns what to send once that commits.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor import tasks
from prospektor.core import credits, ids
from prospektor.db import models
from prospektor.db.partitions import month_of, partition_name, partition_statements
from prospektor.pipeline.events import SearchCancelling
from prospektor.pipeline.models import Search
from prospektor.storage.events import PgEvents
from prospektor.storage.protocol import PLAN, TaskKey
from prospektor.storage.redis import CANCEL_TTL_MS, Coordination, cancel_key
from prospektor.storage.searches import search_params
from prospektor.storage.task_store import NewTask, insert_tasks

CANCEL_TASK = "search.cancel"
CANCELLED = "cancelled"

_REQUEST_CANCEL = text("""
WITH before AS (SELECT id, status FROM searches WHERE id = :search_id AND org_id = :org_id FOR UPDATE)
UPDATE searches s
   SET status = CASE WHEN b.status = 'queued' THEN 'cancelled' ELSE 'cancelling' END,
       stage = CASE WHEN b.status = 'queued' THEN 'done' ELSE s.stage END,
       finished_at = CASE WHEN b.status = 'queued' THEN now() ELSE s.finished_at END,
       cancel_requested_at = now(), cancel_keep_results = :keep, error_code = :code
  FROM before b
 WHERE s.id = b.id AND b.status IN ('queued','running')
RETURNING b.status AS was
""")

_CANCEL_UNSTARTED = text("""
UPDATE search_tasks SET state = 'cancelled', finished_at = now()
 WHERE search_id = :search_id AND state IN ('pending','queued')
""")


# Read after the reservation, which holds the org's row lock: a delete of the org either committed
# before (seen here) or waits for this submit and then cancels its search.
_ORG_LIVE = text("SELECT deleted_at IS NULL FROM orgs WHERE id = :org_id")
_OPEN_SEARCHES = text("""
SELECT id FROM searches WHERE org_id = :org_id AND status IN ('queued','running') ORDER BY id
""")


class OrgDeleted(LookupError):
    """The organisation was deleted while the request was on its way: nothing is written for it."""


@dataclass(frozen=True)
class Submission:
    """Who submitted the search, and the request fields the stages have no use for (`name`, `categories`)."""

    user_id: str | None = None
    api_key_id: str | None = None
    idempotency_key: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


class CancelRequest(BaseModel, frozen=True):
    """`was` is the status the search had, or None when it was not open. `notify`: send `search.cancel`."""

    was: str | None = None
    keep_results: bool = True

    @property
    def notify(self) -> bool:
        return self.was == "running"


async def ensure_lead_partitions(session: AsyncSession, now: datetime | None = None) -> None:
    """Leads of a search live in its month's partitions; create them if the scheduler has not yet."""
    month = month_of(now or datetime.now(UTC))
    present = await session.execute(text("SELECT to_regclass(:name)"), {"name": partition_name("leads", month)})
    if present.scalar_one() is None:
        for statement in partition_statements(month):
            await session.execute(text(statement))


async def submit_search(
    session: AsyncSession,
    org_id: str,
    params: Search,
    origin: str = "cli",
    *,
    budget: int | None = None,
    by: Submission | None = None,
    create_partitions: bool = False,
) -> TaskKey:
    """Reserve credits, insert the `searches` row and its `plan` task. Returns the plan's key: its `search_id` is the new id.

    Raises `credits.InsufficientCredits` (402), `credits.BudgetTooSmall` (422) or `OrgDeleted`; nothing is
    written then. The stored `limit` is the one the reservation pays for. `create_partitions` is for a
    caller that owns the tables (`prospektor-admin`); the API's role cannot, and checks instead.
    """
    by = by or Submission()
    search_id = ids.new_id("srch")
    if create_partitions:
        await ensure_lead_partitions(session)
    held = await credits.reserve_search(
        session, org_id, search_id,
        scoring=bool(params.icp), verifying=params.verifies, finding=params.find_emails,
        limit=params.limit, budget=budget,
    )  # fmt: skip
    if not (await session.execute(_ORG_LIVE, {"org_id": org_id})).scalar():
        raise OrgDeleted(f"Organisation {org_id} was deleted.")
    search = params.model_copy(update={"id": search_id, "limit": held.limit})
    session.add(
        models.Search(
            id=search.id,
            org_id=org_id,
            created_by_user_id=by.user_id,
            api_key_id=by.api_key_id,
            idempotency_key=by.idempotency_key,
            origin=origin,
            params=search_params(search) | dict(by.extra),
            category_query=search.category,
            region_query=search.region,
            lead_limit=search.limit,
            sources=list(dict.fromkeys(["overture", *(params.sources or ())])),
            credits_reserved=held.amount,
            credits_breakdown=held.breakdown,
        )
    )
    await session.flush()
    await credits.record_usage(session, org_id, {"searches": 1})
    created = await insert_tasks(session, [NewTask(search_id=search.id, stage=PLAN)])
    return created.queued[0]


async def request_cancel(session: AsyncSession, org_id: str, search_id: str, *, keep_results: bool = True) -> CancelRequest:
    """What `api` does on cancel: a running search becomes `cancelling`, a queued one `cancelled`."""
    scope = {"search_id": search_id, "org_id": org_id}
    row = (await session.execute(_REQUEST_CANCEL, scope | {"keep": keep_results, "code": CANCELLED})).first()
    if row is None:
        return CancelRequest()
    if row.was == "queued":
        await session.execute(_CANCEL_UNSTARTED, scope)
        # It never started: the whole reservation goes back, in the transaction that ends it.
        await credits.settle_search(session, search_id)
    else:
        await PgEvents(session, org_id).emit(search_id, SearchCancelling(keep_results=keep_results))
    return CancelRequest(was=row.was, keep_results=keep_results)


async def cancel_org_searches(session: AsyncSession, org_id: str) -> list[tuple[str, CancelRequest]]:
    """Cancel every open search of an org that is being deleted; results are not kept.

    In the transaction that deletes the org, which holds the org's row lock: a submit either committed
    before and is found here, or waits and is refused (`OrgDeleted`). Announce each after the commit.
    """
    found = [row.id for row in await session.execute(_OPEN_SEARCHES, {"org_id": org_id})]
    asked = [(search_id, await request_cancel(session, org_id, search_id, keep_results=False)) for search_id in found]
    return [(search_id, request) for search_id, request in asked if request.was is not None]


async def announce_cancel(keys: Coordination, org_id: str, search_id: str, request: CancelRequest) -> None:
    """After the commit: the flag running tasks read, then the task that cancels the rest."""
    if not request.notify:
        return
    await keys.put(cancel_key(search_id), "keep" if request.keep_results else "discard", CANCEL_TTL_MS)
    message = tasks.TaskMessage(org_id=org_id, search_id=search_id, stage="cancel")
    await tasks.enqueue("search", CANCEL_TASK, message)
