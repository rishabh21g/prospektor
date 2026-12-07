"""The durable task protocol over `search_tasks`.

Every function runs in the caller's transaction and never commits. Each state change is one
conditional UPDATE, so a lost race changes nothing and is reported in the return value. The keys a
function returns are messages for the caller to send after it commits.
"""

import json
import random
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.storage.protocol import (
    ADMISSION_DEFER,
    CRAWL_BORROW_BELOW,
    DEFAULT_MAX_RUNNING_SEARCHES,
    FINALIZE,
    PLAN,
    ProtocolSettings,
    TaskKey,
    TaskState,
    backoff,
    get_protocol_settings,
    stage_kind,
    stage_spec,
)

INSERT_CHUNK = 2000


class NewTask(BaseModel, frozen=True):
    """A row to create. Search-level stages start `queued`, per-lead stages `pending`."""

    search_id: str
    stage: str
    lead_id: str = ""
    state: Literal[TaskState.PENDING, TaskState.QUEUED] | None = None
    release_order: int = 0
    input: dict[str, Any] = {}

    def row(self) -> dict[str, Any]:
        spec = stage_spec(self.stage)
        default = TaskState.PENDING if self.lead_id else TaskState.QUEUED
        return {
            "search_id": self.search_id,
            "lead_id": self.lead_id,
            "stage": self.stage,
            "queue": spec.queue,
            "state": str(self.state or default),
            "release_order": self.release_order,
            "max_attempts": spec.max_attempts,
            "input": self.input,
        }


class Inserted(BaseModel, frozen=True):
    """Rows that did not exist before. Send `queued`; run the pump for the queues of `pending`."""

    queued: list[TaskKey] = []
    pending: list[TaskKey] = []


class Claim(BaseModel, frozen=True):
    """A held lease. `attempts` is the fencing token every later call must present."""

    key: TaskKey
    worker: str
    attempts: int
    max_attempts: int
    input: dict[str, Any]
    lease_expires_at: datetime


class Completion(BaseModel, frozen=True):
    won: bool
    queued: list[TaskKey] = []
    pending: list[TaskKey] = []


class Failure(BaseModel, frozen=True):
    """`retry`: send `resend` with its delay. `failed`: attempts are spent. `lost`: roll back."""

    outcome: Literal["retry", "failed", "lost"]
    resend: TaskKey | None = None
    queued: list[TaskKey] = []
    pending: list[TaskKey] = []


class Admission(BaseModel, frozen=True):
    """`started`: the search just began. `resumed`: a retried plan. `deferred`: send `resend`.
    `stopped`: the search is cancelled or over; the task was cancelled."""

    outcome: Literal["started", "resumed", "deferred", "stopped"]
    resend: TaskKey | None = None


class Cancelled(BaseModel, frozen=True):
    cancelled: int
    finalize: TaskKey | None = None


_KEY = "search_id = :search_id AND lead_id = :lead_id AND stage = :stage"
_FENCE = f"{_KEY} AND state = 'running' AND lease_owner = :worker AND attempts = :attempts"

# A successor born after its search stopped running is created cancelled, so a task that was
# mid-flight when the search was cancelled cannot start new work. `finalize` is exempt.
_INSERT = text("""
INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, release_order,
                          max_attempts, input, queued_at, finished_at)
SELECT r.search_id, r.lead_id, r.stage, s.org_id, r.queue, live.state, r.release_order,
       r.max_attempts, r.input,
       CASE WHEN live.state = 'queued' THEN now() END,
       CASE WHEN live.state = 'cancelled' THEN now() END
  FROM jsonb_to_recordset(CAST(:rows AS jsonb))
       AS r(search_id text, lead_id text, stage text, queue text, state text,
            release_order integer, max_attempts smallint, input jsonb)
  JOIN searches s ON s.id = r.search_id
 CROSS JOIN LATERAL (
       SELECT CASE WHEN s.status IN ('queued','running') OR r.stage = 'finalize'
                   THEN r.state ELSE 'cancelled' END AS state) live
ON CONFLICT DO NOTHING
RETURNING search_id, lead_id, stage, org_id, queue, state
""")

_CLAIM = text(f"""
UPDATE search_tasks
   SET state = 'running', attempts = attempts + 1, lease_owner = :worker,
       lease_expires_at = now() + :lease, started_at = coalesce(started_at, now())
 WHERE {_KEY}
   AND (state = 'queued' OR (state = 'running' AND lease_expires_at < now()))
   AND (not_before IS NULL OR not_before <= now())
RETURNING org_id, queue, attempts, max_attempts, input, lease_expires_at
""")

_HEARTBEAT = text(f"UPDATE search_tasks SET lease_expires_at = now() + :lease WHERE {_FENCE}")

_COMPLETE = text(f"""
UPDATE search_tasks
   SET state = 'succeeded', finished_at = now(), result = CAST(:result AS jsonb)
 WHERE {_FENCE}
""")

_RETRY = text(f"""
UPDATE search_tasks
   SET state = 'queued', not_before = now() + :delay, queued_at = now(),
       lease_owner = NULL, lease_expires_at = NULL,
       error_code = :error_code, error_message = :error_message
 WHERE {_FENCE}
""")

_FAIL = text(f"""
UPDATE search_tasks
   SET state = 'failed', finished_at = now(), lease_owner = NULL, lease_expires_at = NULL,
       error_code = :error_code, error_message = :error_message
 WHERE {_FENCE}
""")

_EXPIRE_LEASE = text(f"UPDATE search_tasks SET lease_expires_at = now() WHERE {_FENCE}")

# The attempt is handed back: a deferral is not a failure.
_DEFER = text(f"""
UPDATE search_tasks
   SET state = 'queued', attempts = attempts - 1, not_before = now() + :delay, queued_at = now(),
       lease_owner = NULL, lease_expires_at = NULL
 WHERE {_FENCE}
""")

_CANCEL_CLAIMED = text(f"""
UPDATE search_tasks
   SET state = 'cancelled', finished_at = now(), lease_owner = NULL, lease_expires_at = NULL
 WHERE {_FENCE}
""")

_ADMISSION_LOCK = text("SELECT pg_advisory_xact_lock(hashtext('admission ' || :org))")

# Count and transition in one statement; the lock keeps two plans of one org from both passing.
_START_SEARCH = text("""
UPDATE searches s
   SET status = 'running', stage = 'planning', started_at = coalesce(s.started_at, now()),
       last_progress_at = now(), deadline_at = coalesce(s.deadline_at, now() + :max_run)
  FROM orgs o
 WHERE s.id = :search_id AND o.id = s.org_id AND s.status = 'queued'
   AND (SELECT count(*) FROM searches r
         WHERE r.org_id = s.org_id AND r.status IN ('running','cancelling'))
       < coalesce((o.settings->>'max_running_searches')::integer, :default_limit)
RETURNING s.id
""")

_SEARCH_STATUS = text("SELECT status FROM searches WHERE id = :search_id")

_NEXT_PLAN = text("""
UPDATE search_tasks t
   SET not_before = NULL, queued_at = now()
 WHERE t.stage = 'plan' AND t.lead_id = '' AND t.state = 'queued'
   AND t.search_id = (SELECT id FROM searches
                       WHERE org_id = :org AND status = 'queued'
                       ORDER BY created_at, id LIMIT 1)
RETURNING t.search_id, t.lead_id, t.stage, t.org_id, t.queue
""")

_PUMP_LOCKS = text("""
SELECT pg_advisory_xact_lock(hashtext(w.org_id || ':' || w.queue))
  FROM unnest(CAST(:orgs AS text[]), CAST(:queues AS text[])) AS w(org_id, queue)
""")

# Both are SECURITY DEFINER functions: the borrow rule counts every org's
# queued crawls, and the crawl role releases a `merge` row it may not see. Row-level security
# would hide those rows from the caller.
_QUEUED_CRAWLS = text("SELECT queued_crawl_tasks(:threshold)")

# Promote `pending` rows to `queued` where a window has room, for any number of (org, queue) windows at once.
_PUMP = text("""
SELECT search_id, lead_id, stage, org_id, queue
  FROM pump_task_windows(CAST(:orgs AS text[]), CAST(:queues AS text[]),
                         :crawl, :enrich, :search, :browser)
""")

# The crawl role cannot read `searches`, so its successors are created by a function that takes
# only the finished task's lead and a `merge` or `browser` stage.
_CRAWL_SUCCESSOR = text("""
SELECT search_id, lead_id, stage, org_id, queue, state
  FROM add_crawl_successor(:search_id, :lead_id, :stage, CAST(:input AS jsonb), :max_attempts)
""")
CRAWL_ROLE_QUEUES = frozenset({"crawl", "browser"})
_CRAWL_SUCCESSOR_KINDS = frozenset({"merge", "browser"})

# The primary key decides between two workers that both saw the search empty.
_MAYBE_FINALIZE = text("""
INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, max_attempts, queued_at)
SELECT s.id, '', 'finalize', s.org_id, :queue, 'queued', :max_attempts, now()
  FROM searches s
 WHERE s.id = :search_id AND s.status IN ('running','cancelling')
   AND NOT EXISTS (SELECT 1 FROM search_tasks t
                    WHERE t.search_id = s.id AND t.state IN ('pending','queued','running'))
ON CONFLICT DO NOTHING
RETURNING search_id, lead_id, stage, org_id, queue
""")

_CANCEL_OPEN = text("""
UPDATE search_tasks t
   SET state = 'cancelled', finished_at = now()
  FROM searches s
 WHERE t.search_id = ANY(:search_ids) AND t.state IN ('pending','queued') AND t.stage <> 'finalize'
   AND s.id = t.search_id AND s.status = 'cancelling'
RETURNING t.search_id
""")

# A finalize that already died is given a fresh start, so a wound-down search can still end.
_FORCE_FINALIZE = text("""
INSERT INTO search_tasks (search_id, lead_id, stage, org_id, queue, state, max_attempts, queued_at)
SELECT s.id, '', 'finalize', s.org_id, :queue, 'queued', :max_attempts, now()
  FROM searches s
 WHERE s.id = ANY(:search_ids) AND s.status = 'cancelling'
ON CONFLICT (search_id, lead_id, stage) DO UPDATE
   SET state = 'queued', attempts = 0, not_before = NULL, queued_at = now(), finished_at = NULL,
       lease_owner = NULL, lease_expires_at = NULL, error_code = NULL, error_message = NULL
 WHERE search_tasks.state NOT IN ('pending','queued','running')
RETURNING search_id, lead_id, stage, org_id, queue
""")


def key_of(row: Any, delay: timedelta | None = None) -> TaskKey:
    return TaskKey(
        search_id=row.search_id, lead_id=row.lead_id, stage=row.stage, org_id=row.org_id, queue=row.queue, delay=delay
    )


def _fence(claim: Claim) -> dict[str, Any]:
    key = claim.key
    return {
        "search_id": key.search_id,
        "lead_id": key.lead_id,
        "stage": key.stage,
        "worker": claim.worker,
        "attempts": claim.attempts,
    }


def _finalize_params() -> dict[str, Any]:
    spec = stage_spec(FINALIZE)
    return {"queue": spec.queue, "max_attempts": spec.max_attempts}


def _inserted(rows: Sequence[Any]) -> Inserted:
    queued = [key_of(row) for row in rows if row.state == TaskState.QUEUED]
    pending = [key_of(row) for row in rows if row.state == TaskState.PENDING]
    return Inserted(queued=queued, pending=pending)


async def insert_tasks(session: AsyncSession, tasks: Sequence[NewTask]) -> Inserted:
    """Create rows that do not exist yet; an existing key is left untouched."""
    created: list[Any] = []
    rows = [task.row() for task in tasks]
    for start in range(0, len(rows), INSERT_CHUNK):
        chunk = json.dumps(rows[start : start + INSERT_CHUNK])
        created += (await session.execute(_INSERT, {"rows": chunk})).all()
    return _inserted(created)


def _crawl_role_may_create(held: Claim, task: NewTask) -> bool:
    own_lead = (task.search_id, task.lead_id) == (held.key.search_id, held.key.lead_id)
    return own_lead and bool(task.lead_id) and stage_kind(task.stage) in _CRAWL_SUCCESSOR_KINDS


async def _insert_successors(session: AsyncSession, held: Claim, successors: Sequence[NewTask]) -> Inserted:
    """The rows that follow `held`, which the caller has just completed or failed in this transaction.

    What follows a crawl goes through `add_crawl_successor`, the crawl role's only way to create
    a row. Any other successor takes the plain insert, which that role is refused.
    """
    if held.key.queue not in CRAWL_ROLE_QUEUES:
        return await insert_tasks(session, successors)
    plain = [task for task in successors if not _crawl_role_may_create(held, task)]
    created = await insert_tasks(session, plain)
    rows: list[Any] = []
    for task in successors:
        if task in plain:
            continue
        row = task.row()
        params = {name: row[name] for name in ("search_id", "lead_id", "stage", "max_attempts")}
        rows += (await session.execute(_CRAWL_SUCCESSOR, params | {"input": json.dumps(row["input"])})).all()
    through_function = _inserted(rows)
    return Inserted(queued=created.queued + through_function.queued, pending=created.pending + through_function.pending)


async def claim(
    session: AsyncSession,
    *,
    search_id: str,
    stage: str,
    worker: str,
    lead_id: str = "",
    lease: timedelta | None = None,
) -> Claim | None:
    """Take the lease. None means done, held, cancelled or not due: acknowledge and stop.

    Commit before doing the work, so the lease is visible to everyone else.
    """
    params = {
        "search_id": search_id,
        "lead_id": lead_id,
        "stage": stage,
        "worker": worker,
        "lease": lease or stage_spec(stage).lease,
    }
    row = (await session.execute(_CLAIM, params)).first()
    if row is None:
        return None
    key = TaskKey(search_id=search_id, lead_id=lead_id, stage=stage, org_id=row.org_id, queue=row.queue)
    return Claim(
        key=key,
        worker=worker,
        attempts=row.attempts,
        max_attempts=row.max_attempts,
        input=row.input,
        lease_expires_at=row.lease_expires_at,
    )


async def heartbeat(session: AsyncSession, held: Claim, lease: timedelta | None = None) -> bool:
    """Extend the lease. False means it was taken over: stop working."""
    params = {**_fence(held), "lease": lease or stage_spec(held.key.stage).lease}
    return (await session.execute(_HEARTBEAT, params)).rowcount == 1


async def complete(
    session: AsyncSession,
    held: Claim,
    *,
    result: dict[str, Any] | None = None,
    successors: Sequence[NewTask] = (),
) -> Completion:
    """Mark the task succeeded and create its successors, in the transaction holding its writes.

    `won=False` means another worker took over: the caller must roll the transaction back.
    """
    params = {**_fence(held), "result": None if result is None else json.dumps(result)}
    if (await session.execute(_COMPLETE, params)).rowcount != 1:
        return Completion(won=False)
    created = await _insert_successors(session, held, successors)
    return Completion(won=True, queued=created.queued, pending=created.pending)


async def fail(
    session: AsyncSession,
    held: Claim,
    *,
    error_code: str,
    error_message: str | None = None,
    retryable: bool = True,
    delay: timedelta | None = None,
    successors: Sequence[NewTask] = (),
) -> Failure:
    """Retry with backoff while attempts remain, else mark `failed` and create `successors`.

    `delay` replaces the backoff (a provider's Retry-After). `successors` are the rows a final
    failure still warrants, such as the `merge` of a lead whose crawl failed.
    """
    report = {**_fence(held), "error_code": error_code, "error_message": error_message}
    if retryable and held.attempts < held.max_attempts:
        wait = delay or backoff(held.attempts, random.random())
        if (await session.execute(_RETRY, {**report, "delay": wait})).rowcount != 1:
            return Failure(outcome="lost")
        return Failure(outcome="retry", resend=held.key.model_copy(update={"delay": wait}))
    if (await session.execute(_FAIL, report)).rowcount != 1:
        return Failure(outcome="lost")
    created = await _insert_successors(session, held, successors)
    return Failure(outcome="failed", queued=created.queued, pending=created.pending)


async def release(session: AsyncSession, held: Claim, *, defer: timedelta | None = None) -> TaskKey | None:
    """Give the task up unfinished. None means the lease was already lost.

    Without `defer` (a worker shutting down) the lease expires now and the attempt stays counted.
    With `defer` the row goes back to `queued`, due after the delay, and the attempt is returned.
    """
    if defer is None:
        released = await session.execute(_EXPIRE_LEASE, _fence(held))
        return held.key if released.rowcount == 1 else None
    released = await session.execute(_DEFER, {**_fence(held), "delay": defer})
    return held.key.model_copy(update={"delay": defer}) if released.rowcount == 1 else None


async def cancel(session: AsyncSession, held: Claim) -> bool:
    """Mark a claimed task `cancelled`: its search was cancelled before the work began. False if the lease was lost."""
    return (await session.execute(_CANCEL_CLAIMED, _fence(held))).rowcount == 1


async def start_search(session: AsyncSession, held: Claim, settings: ProtocolSettings | None = None) -> Admission:
    """`queued → running` for a claimed `plan`, under the org's limit on running searches."""
    if held.key.stage != PLAN:
        raise ValueError(f"only a plan task starts a search, not {held.key.stage!r}")
    settings = settings or get_protocol_settings()
    search = {"search_id": held.key.search_id}
    await session.execute(_ADMISSION_LOCK, {"org": held.key.org_id})
    limits = {"max_run": timedelta(minutes=settings.search_max_minutes), "default_limit": DEFAULT_MAX_RUNNING_SEARCHES}
    if (await session.execute(_START_SEARCH, {**search, **limits})).first() is not None:
        return Admission(outcome="started")
    status = (await session.execute(_SEARCH_STATUS, search)).scalar_one_or_none()
    if status == "running":
        return Admission(outcome="resumed")
    if status == "queued":
        return Admission(outcome="deferred", resend=await release(session, held, defer=ADMISSION_DEFER))
    await cancel(session, held)
    return Admission(outcome="stopped")


async def next_queued_plan(session: AsyncSession, org_id: str) -> TaskKey | None:
    """The `plan` of the org's oldest queued search, made due now. `finalize` sends it last."""
    row = (await session.execute(_NEXT_PLAN, {"org": org_id})).first()
    return None if row is None else key_of(row)


async def pump_windows(
    session: AsyncSession, windows: Sequence[tuple[str, str]], settings: ProtocolSettings | None = None
) -> list[TaskKey]:
    """Promote `pending` rows to `queued` in each (org, queue) window that has room."""
    if not windows:
        return []
    settings = settings or get_protocol_settings()
    ordered = sorted(set(windows))  # one lock order for every caller
    scope = {"orgs": [org for org, _ in ordered], "queues": [queue for _, queue in ordered]}
    await session.execute(_PUMP_LOCKS, scope)
    sizes = {
        "crawl": await _crawl_window(session, settings) if "crawl" in scope["queues"] else 0,
        "enrich": settings.window("enrich"),
        "search": settings.window("search"),
        "browser": settings.window("browser"),
    }
    return [key_of(row) for row in await session.execute(_PUMP, {**scope, **sizes})]


async def pump(
    session: AsyncSession, org_id: str, queue: str, settings: ProtocolSettings | None = None
) -> list[TaskKey]:
    """One window. Holds that window's advisory lock until the caller commits."""
    return await pump_windows(session, [(org_id, queue)], settings)


async def _crawl_window(session: AsyncSession, settings: ProtocolSettings) -> int:
    """The borrow rule: the wide window while the crawl queue is nearly empty everywhere."""
    if settings.crawl_org_window_max <= settings.crawl_org_window:
        return settings.crawl_org_window
    waiting = (await session.execute(_QUEUED_CRAWLS, {"threshold": CRAWL_BORROW_BELOW})).scalar_one()
    return settings.crawl_org_window_max if waiting < CRAWL_BORROW_BELOW else settings.crawl_org_window


async def maybe_finalize(session: AsyncSession, search_id: str) -> TaskKey | None:
    """Fan-in: create `finalize` once the search has no open task. None if not yet, or already there."""
    row = (await session.execute(_MAYBE_FINALIZE, {"search_id": search_id, **_finalize_params()})).first()
    return None if row is None else key_of(row)


async def cancel_and_finalize(session: AsyncSession, search_ids: Sequence[str]) -> tuple[dict[str, int], list[TaskKey]]:
    """For searches already `cancelling`: cancel what has not started, and make `finalize` runnable."""
    scope = {"search_ids": list(search_ids)}
    counts: dict[str, int] = {}
    for row in await session.execute(_CANCEL_OPEN, scope):
        counts[row.search_id] = counts.get(row.search_id, 0) + 1
    finalizers = await session.execute(_FORCE_FINALIZE, {**scope, **_finalize_params()})
    return counts, [key_of(row) for row in finalizers]


async def cancel_open_tasks(session: AsyncSession, search_id: str) -> Cancelled:
    """The `search.cancel` task. Does nothing unless `api` has set the search `cancelling`."""
    counts, finalizers = await cancel_and_finalize(session, [search_id])
    return Cancelled(cancelled=counts.get(search_id, 0), finalize=finalizers[0] if finalizers else None)
