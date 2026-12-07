"""The scheduler's repairs over `search_tasks` and `searches`.

Each sweep is a bounded, set-based change in the caller's transaction and returns the messages
to send once that commits. Rows are picked with FOR UPDATE SKIP LOCKED and every update repeats
its predicate, so two schedulers, or a sweep and a worker on the same row, cannot both act on it.
`reconcile` and `reap` run the sweeps concurrently, one session each.
"""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.storage.protocol import (
    STALL_TRIES,
    SWEEP_BATCH,
    ProtocolSettings,
    TaskKey,
    TaskState,
    get_protocol_settings,
)
from prospektor.storage.task_store import (
    Inserted,
    NewTask,
    _finalize_params,
    cancel_and_finalize,
    insert_tasks,
    key_of,
    pump_windows,
)

LEASE_EXPIRED = "lease_expired"
DEADLINE = "deadline"
STALLED = "stalled"
# Stall tries are spaced by the reaper's period; a rerun sooner than this does not count again.
STALL_TRY_SPACING = timedelta(minutes=4)

FailureSuccessors = Callable[[TaskKey], Sequence[NewTask]]


class ExpiredLeases(BaseModel, frozen=True):
    """Send `requeued` and `successors.queued`. `failed` ran out of attempts."""

    requeued: list[TaskKey] = []
    failed: list[TaskKey] = []
    successors: Inserted = Inserted()


class Reaped(BaseModel, frozen=True):
    """A search wound down. The caller sets its cancel flag in Redis and sends `finalize`."""

    search_id: str
    org_id: str
    error_code: str
    cancelled: int = 0
    finalize: TaskKey | None = None


class Stalled(BaseModel, frozen=True):
    """`resend`: open tasks of searches on their first tries. `reaped`: searches given up on."""

    resend: list[TaskKey] = []
    reaped: list[Reaped] = []


class Reconciled(BaseModel, frozen=True):
    expired: ExpiredLeases = ExpiredLeases()
    orphans: list[TaskKey] = []
    pumped: list[TaskKey] = []
    finalizers: list[TaskKey] = []

    @property
    def send(self) -> list[TaskKey]:
        return [*self.expired.requeued, *self.expired.successors.queued, *self.orphans, *self.pumped, *self.finalizers]


class ReapedSearches(BaseModel, frozen=True):
    deadline: list[Reaped] = []
    stalled: Stalled = Stalled()

    @property
    def send(self) -> list[TaskKey]:
        reaped = [*self.deadline, *self.stalled.reaped]
        return [*self.stalled.resend, *(search.finalize for search in reaped if search.finalize)]


# `attempts` is left alone: the next claim counts the next attempt.
_EXPIRED_LEASES = text("""
WITH picked AS (
    SELECT search_id, lead_id, stage FROM search_tasks
     WHERE state = 'running' AND lease_expires_at < now()
     ORDER BY lease_expires_at
     LIMIT :batch
     FOR UPDATE SKIP LOCKED)
UPDATE search_tasks t
   SET state = CASE WHEN t.attempts < t.max_attempts THEN 'queued' ELSE 'failed' END,
       queued_at = CASE WHEN t.attempts < t.max_attempts THEN now() ELSE t.queued_at END,
       finished_at = CASE WHEN t.attempts < t.max_attempts THEN NULL ELSE now() END,
       error_code = CASE WHEN t.attempts < t.max_attempts THEN t.error_code ELSE :error_code END,
       not_before = NULL, lease_owner = NULL, lease_expires_at = NULL
  FROM picked p
 WHERE (t.search_id, t.lead_id, t.stage) = (p.search_id, p.lead_id, p.stage)
   AND t.state = 'running' AND t.lease_expires_at < now()
RETURNING t.search_id, t.lead_id, t.stage, t.org_id, t.queue, t.state
""")

_ORPHAN_QUEUED = text("""
WITH picked AS (
    SELECT search_id, lead_id, stage FROM search_tasks
     WHERE state = 'queued' AND coalesce(queued_at, created_at) < now() - :age
       AND (not_before IS NULL OR not_before <= now())
     ORDER BY queue, queued_at
     LIMIT :batch
     FOR UPDATE SKIP LOCKED)
UPDATE search_tasks t SET queued_at = now()
  FROM picked p
 WHERE (t.search_id, t.lead_id, t.stage) = (p.search_id, p.lead_id, p.stage)
   AND t.state = 'queued'
RETURNING t.search_id, t.lead_id, t.stage, t.org_id, t.queue
""")

_PENDING_WINDOWS = text("""
SELECT DISTINCT org_id, queue FROM search_tasks
 WHERE state = 'pending' ORDER BY org_id, queue LIMIT :batch
""")

_FINISHED_SEARCHES = text("""
INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, max_attempts, queued_at)
SELECT s.id, '', 'finalize', s.org_id, :queue, 'queued', :max_attempts, now()
  FROM searches s
 WHERE s.status IN ('running','cancelling')
   AND NOT EXISTS (SELECT 1 FROM search_tasks t
                    WHERE t.search_id = s.id
                      AND (t.state IN ('pending','queued','running') OR t.stage = 'finalize'))
 LIMIT :batch
ON CONFLICT DO NOTHING
RETURNING search_id, lead_id, stage, org_id, queue
""")

# A search whose finalize is already open is on its way out and is left alone.
_PAST_DEADLINE = text("""
SELECT s.id FROM searches s
 WHERE s.status IN ('running','cancelling') AND s.deadline_at < now()
   AND NOT EXISTS (SELECT 1 FROM search_tasks t
                    WHERE t.search_id = s.id AND t.stage = 'finalize'
                      AND t.state IN ('pending','queued','running'))
 ORDER BY s.deadline_at
 LIMIT :batch
 FOR UPDATE OF s SKIP LOCKED
""")

# `tries` counts the stall warnings since the search last made progress; `due` spaces them.
_STALLED = text("""
SELECT s.id, w.tries, (w.latest IS NULL OR w.latest < now() - :spacing) AS due
  FROM searches s
 CROSS JOIN LATERAL (
       SELECT count(*) AS tries, max(e.at) AS latest FROM search_events e
        WHERE e.search_id = s.id AND e.type = 'search.warning' AND e.data->>'code' = 'stalled'
          AND e.at > coalesce(s.last_progress_at, s.started_at, s.created_at)) w
 WHERE s.status IN ('running','cancelling')
   AND coalesce(s.last_progress_at, s.started_at, s.created_at) < now() - :stall
 ORDER BY s.last_progress_at
 LIMIT :batch
 FOR UPDATE OF s SKIP LOCKED
""")

# The warning does not touch last_progress_at: a reaper's try is not progress.
_RECORD_STALL_TRY = text("""
WITH issued AS (
    UPDATE searches SET event_seq = event_seq + 1
     WHERE id = ANY(:search_ids)
    RETURNING id, org_id, event_seq)
INSERT INTO search_events (search_id, seq, org_id, type, data, message)
SELECT id, event_seq, org_id, 'search.warning', '{"code": "stalled"}',
       'No progress for a while; the open tasks were sent again.'
  FROM issued
""")

_RESEND_OPEN = text("""
UPDATE search_tasks t SET queued_at = now()
 WHERE t.search_id = ANY(:search_ids) AND t.state = 'queued'
   AND (t.not_before IS NULL OR t.not_before <= now())
RETURNING t.search_id, t.lead_id, t.stage, t.org_id, t.queue
""")

# A user's own cancellation keeps its flags; only a running search takes the reaper's reason.
_WIND_DOWN = text("""
WITH before AS (
    SELECT id, status FROM searches WHERE id = ANY(:search_ids) FOR UPDATE)
UPDATE searches s
   SET status = 'cancelling',
       cancel_requested_at = coalesce(s.cancel_requested_at, now()),
       cancel_keep_results = coalesce(s.cancel_keep_results, true),
       error_code = CASE WHEN b.status = 'running' THEN :error_code ELSE s.error_code END
  FROM before b
 WHERE s.id = b.id AND b.status IN ('running','cancelling')
RETURNING s.id, s.org_id, b.status AS was
""")


async def requeue_expired_leases(
    session: AsyncSession, *, failure_successors: FailureSuccessors | None = None, batch: int = SWEEP_BATCH
) -> ExpiredLeases:
    """Dead workers' tasks go back to `queued`, or to `failed` once their attempts are spent.

    `failure_successors` names the rows a final failure still warrants; they are created here,
    in the transaction that fails the task, so fan-in never sees the search empty in between.
    """
    rows = (await session.execute(_EXPIRED_LEASES, {"batch": batch, "error_code": LEASE_EXPIRED})).all()
    requeued = [key_of(row) for row in rows if row.state == TaskState.QUEUED]
    failed = [key_of(row) for row in rows if row.state == TaskState.FAILED]
    wanted = [task for key in failed for task in failure_successors(key)] if failure_successors else []
    return ExpiredLeases(requeued=requeued, failed=failed, successors=await insert_tasks(session, wanted))


async def resend_orphan_queued(
    session: AsyncSession, *, older_than: timedelta | None = None, batch: int = SWEEP_BATCH
) -> list[TaskKey]:
    """Due `queued` rows nobody claimed for 120 s: their message was probably lost. Re-send."""
    age = older_than or timedelta(seconds=get_protocol_settings().orphan_queued_s)
    return [key_of(row) for row in await session.execute(_ORPHAN_QUEUED, {"age": age, "batch": batch})]


async def pump_idle_pending(
    session: AsyncSession, settings: ProtocolSettings | None = None, *, batch: int = SWEEP_BATCH
) -> list[TaskKey]:
    """Run the pump for every (org, queue) that has `pending` rows; a full window releases none."""
    windows = [(row.org_id, row.queue) for row in await session.execute(_PENDING_WINDOWS, {"batch": batch})]
    return await pump_windows(session, windows, settings)


async def finalize_finished_searches(session: AsyncSession, *, batch: int = SWEEP_BATCH) -> list[TaskKey]:
    """Open searches with no open task and no `finalize` row: the fan-in check was lost."""
    rows = await session.execute(_FINISHED_SEARCHES, {"batch": batch, **_finalize_params()})
    return [key_of(row) for row in rows]


async def reap_deadline(session: AsyncSession, *, batch: int = SWEEP_BATCH) -> list[Reaped]:
    """Searches past `deadline_at`: as a cancel that keeps the results, `error_code = 'deadline'`."""
    due = (await session.execute(_PAST_DEADLINE, {"batch": batch})).scalars().all()
    return await _wind_down(session, due, DEADLINE)


async def reap_stalled(
    session: AsyncSession, *, stall: timedelta | None = None, batch: int = SWEEP_BATCH
) -> Stalled:
    """Searches with no progress: twice re-send their open tasks, the third time wind them down."""
    stall = stall or timedelta(minutes=get_protocol_settings().search_stall_minutes)
    found = (await session.execute(_STALLED, {"stall": stall, "spacing": STALL_TRY_SPACING, "batch": batch})).all()
    retry = [row.id for row in found if row.due and row.tries < STALL_TRIES - 1]
    give_up = [row.id for row in found if row.due and row.tries >= STALL_TRIES - 1]
    resend: list[TaskKey] = []
    if retry:
        await session.execute(_RECORD_STALL_TRY, {"search_ids": retry})
        resend = [key_of(row) for row in await session.execute(_RESEND_OPEN, {"search_ids": retry})]
    return Stalled(resend=resend, reaped=await _wind_down(session, give_up, STALLED))


async def _wind_down(session: AsyncSession, search_ids: Sequence[str], error_code: str) -> list[Reaped]:
    if not search_ids:
        return []
    scope = {"search_ids": list(search_ids)}
    moved = (await session.execute(_WIND_DOWN, {**scope, "error_code": error_code})).all()
    counts, finalizers = await cancel_and_finalize(session, [row.id for row in moved])
    finalize = {key.search_id: key for key in finalizers}
    return [
        Reaped(
            search_id=row.id,
            org_id=row.org_id,
            error_code=error_code,
            cancelled=counts.get(row.id, 0),
            finalize=finalize.get(row.id),
        )
        for row in moved
        if row.was == "running" or row.id in finalize or row.id in counts
    ]


async def _in_own_transaction(sessions: async_sessionmaker[AsyncSession], sweep: Callable[..., Awaitable[Any]]) -> Any:
    async with sessions() as session, session.begin():
        return await sweep(session)


async def reconcile(
    sessions: async_sessionmaker[AsyncSession],
    *,
    failure_successors: FailureSuccessors | None = None,
    settings: ProtocolSettings | None = None,
) -> Reconciled:
    """The 30-second job: its four sweeps at once, each committed on its own session."""
    settings = settings or get_protocol_settings()
    orphan_age = timedelta(seconds=settings.orphan_queued_s)
    expired, orphans, pumped, finalizers = await asyncio.gather(
        _in_own_transaction(sessions, lambda s: requeue_expired_leases(s, failure_successors=failure_successors)),
        _in_own_transaction(sessions, lambda s: resend_orphan_queued(s, older_than=orphan_age)),
        _in_own_transaction(sessions, lambda s: pump_idle_pending(s, settings)),
        _in_own_transaction(sessions, finalize_finished_searches),
    )
    return Reconciled(expired=expired, orphans=orphans, pumped=pumped, finalizers=finalizers)


async def reap(sessions: async_sessionmaker[AsyncSession], *, settings: ProtocolSettings | None = None) -> ReapedSearches:
    """The 5-minute job's Postgres half: the deadline and stall reapers at once."""
    settings = settings or get_protocol_settings()
    stall = timedelta(minutes=settings.search_stall_minutes)
    deadline, stalled = await asyncio.gather(
        _in_own_transaction(sessions, reap_deadline),
        _in_own_transaction(sessions, lambda s: reap_stalled(s, stall=stall)),
    )
    return ReapedSearches(deadline=deadline, stalled=stalled)
