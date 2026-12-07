"""The task protocol around a stage, once: claim, work, complete or fail, then the after-commit steps.

Every handler is `run_stage(message, body)`. The body does the stage's writes on the task's own
session and returns what follows; it never commits the completion itself.
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db import org_sessions
from prospektor.pipeline.events import Event, Tick, message
from prospektor.pipeline.ports import AiSteps, Ports, Scratch
from prospektor.storage import task_store
from prospektor.storage.ports import build_ports
from prospektor.storage.protocol import FINALIZE, StageSpec, TaskKey, stage_kind, stage_spec
from prospektor.storage.redis import cancel_key
from prospektor.storage.scratch import KvScratch
from prospektor.storage.task_store import Claim, NewTask
from prospektor.tasks import TaskMessage
from prospektor.verify.provider import Verifier
from prospektor.workers.graph import failure_successors
from prospektor.workers.runtime import Runtime, Sessions, get_runtime, throttle_key

logger = logging.getLogger(__name__)

THROTTLE_MS = 2000
_ERROR_MESSAGE_CHARS = 500
# The stages whose completions are counted per lead in the progress hash.
_COUNTED = frozenset({"crawl", "merge", "enrich", "score", "opener"})


@dataclass(frozen=True)
class Done:
    """The stage's writes are on the session; complete the task and create these rows with them."""

    result: dict[str, Any] | None = None
    successors: Sequence[NewTask] = ()
    counts: dict[str, int] = field(default_factory=dict)  # extra progress counters to bump
    then: Callable[[], Awaitable[None]] | None = None  # runs after the commit


@dataclass(frozen=True)
class Settled:
    """The body changed the task row itself (deferred or cancelled it): commit, then send these."""

    send: Sequence[TaskKey] = ()


class Fatal(Exception):
    """An error no retry can fix. `code` and the message are stored on the task row."""

    def __init__(self, code: str, text: str):
        super().__init__(text)
        self.code = code


class Defer(Exception):
    """Put the task back, due after `delay`, without using an attempt."""

    def __init__(self, delay: timedelta):
        super().__init__(f"deferred for {delay}")
        self.delay = delay


class EventBuffer:
    """Events are announced only once the transaction that stored them has committed."""

    def __init__(self) -> None:
        self._held: list[tuple[str, int | None, Event]] = []

    async def add(self, search_id: str, seq: int | None, event: Event) -> None:
        self._held.append((search_id, seq, event))

    def drain(self) -> list[tuple[str, dict[str, Any]]]:
        held, self._held = self._held, []
        return [(search_id, _payload(seq, event)) for search_id, seq, event in held]


def _payload(seq: int | None, event: Event) -> dict[str, Any]:
    """The channel payload of a search's events: a stored event carries its `seq`, a tick does not."""
    if seq is None:
        return {"type": event.type, **event.data}
    return {
        "seq": seq,
        "type": event.type,
        "stage": getattr(event, "stage", None),
        "at": datetime.now(UTC).isoformat(),
        "data": event.data,
        "message": message(event),
    }


@dataclass
class TaskContext:
    """One claimed task: its session, its lease and what it will announce after the commit."""

    runtime: Runtime
    sessions: Sessions
    session: AsyncSession
    held: Claim
    events: EventBuffer = field(default_factory=EventBuffer)
    on_exit: list[Callable[[], Awaitable[None]]] = field(default_factory=list)

    @property
    def key(self) -> TaskKey:
        return self.held.key

    @property
    def search_id(self) -> str:
        return self.held.key.search_id

    @property
    def lead_id(self) -> str:
        return self.held.key.lead_id

    @property
    def org_id(self) -> str:
        return self.held.key.org_id

    async def allow_progress(self, search_id: str, stage: str) -> bool:
        """The 2-second throttle on stored `stage.progress` events."""
        try:
            return await self.runtime.keys.acquire(throttle_key(search_id, stage), "1", THROTTLE_MS)
        except Exception:
            return False

    async def ports(
        self,
        *,
        releases: dict[str, str] | None = None,
        connections: dict[str, str] | None = None,
        scratch: Scratch | None = None,
        verifier: Verifier | None = None,
        ai: AiSteps | None = None,
    ) -> Ports:
        """The stages' ports over this task's session. Not for the crawl role: they are tenant ports."""
        runtime = self.runtime
        return await build_ports(
            self.session,
            self.org_id,
            places=runtime.places,
            scratch=scratch or KvScratch(runtime.scratch_store),
            check_mx=runtime.check_mx,
            mail_profile=runtime.mail_profile,
            releases=releases,
            connections=connections,
            publish=self.events.add,
            allow_progress=self.allow_progress,
            verifier=verifier,
            ai=ai,
        )


Body = Callable[[TaskContext], Awaitable[Done | Settled]]


async def _guarded(step: str, key: TaskKey, work: Awaitable[None]) -> None:
    """An after-commit step never fails its task: the row is committed and the sweeps repair the rest."""
    try:
        await work
    except Exception:
        logger.warning("%s failed after %s/%s/%s committed", step, key.search_id, key.lead_id, key.stage, exc_info=True)


async def _cancel_requested(runtime: Runtime, search_id: str) -> bool:
    try:
        return await runtime.keys.get(cancel_key(search_id)) is not None
    except Exception:
        return False


async def _pump(ctx: TaskContext, windows: set[tuple[str, str]]) -> None:
    async with ctx.sessions() as session:
        released = await task_store.pump_windows(session, sorted(windows), ctx.runtime.protocol)
        await session.commit()
    await ctx.runtime.send(released)


async def _fan_in(ctx: TaskContext) -> None:
    async with ctx.sessions() as session:
        finalize = await task_store.maybe_finalize(session, ctx.search_id)
        await session.commit()
    if finalize:
        await ctx.runtime.send([finalize])


async def _announce(ctx: TaskContext, counts: dict[str, int]) -> None:
    progress = ctx.runtime.progress
    for search_id, payload in ctx.events.drain():
        await progress.publish(search_id, payload)
    if not counts:
        return
    totals = await progress.add(ctx.search_id, counts)
    kind = stage_kind(ctx.key.stage)
    if f"{kind}_done" in counts:
        tick = Tick(stage=kind, done=totals.get(f"{kind}_done", 0), total=totals.get(f"{kind}_total", 0))
        await progress.publish(ctx.search_id, _payload(None, tick))


async def _after_commit(
    ctx: TaskContext, queued: Sequence[TaskKey], pending: Sequence[TaskKey], counts: dict[str, int]
) -> None:
    """Send the successors, run the pump ("one out, one in"), check fan-in, announce: all at once."""
    key = ctx.key
    windows = {(key.org_id, key.queue)} | {(task.org_id, task.queue) for task in pending}
    steps = [
        _guarded("send", key, ctx.runtime.send(queued)),
        _guarded("pump", key, _pump(ctx, windows)),
        _guarded("announce", key, _announce(ctx, counts)),
    ]
    # A crawl is always followed by a merge, whose own fan-in ends the search; the crawl role
    # cannot read `searches` to check it.
    if key.queue not in task_store.CRAWL_ROLE_QUEUES:
        steps.append(_guarded("fan-in", key, _fan_in(ctx)))
    await asyncio.gather(*steps)


async def _work(ctx: TaskContext, body: Body, spec: StageSpec) -> Done | Settled:
    """Run the body under the task timeout, extending the lease meanwhile when the stage asks for it."""
    worker = asyncio.current_task()
    lost = False

    async def beat() -> None:
        nonlocal lost
        while True:
            await asyncio.sleep(spec.heartbeat_every.total_seconds())
            try:
                # Its own session: the body is using the task's.
                async with ctx.sessions() as session, session.begin():
                    alive = await task_store.heartbeat(session, ctx.held, spec.lease)
            except Exception:
                logger.warning("heartbeat failed; trying again", exc_info=True)
                continue
            if not alive:
                lost = True
                worker.cancel()
                return

    beater = asyncio.create_task(beat()) if spec.heartbeat else None
    try:
        async with asyncio.timeout(spec.timeout.total_seconds() if spec.timeout else None):
            return await body(ctx)
    except asyncio.CancelledError:
        if lost:
            worker.uncancel()
            raise LeaseLost from None
        raise
    finally:
        if beater:
            beater.cancel()
            await asyncio.gather(beater, return_exceptions=True)


class LeaseLost(Exception):
    """Another worker took the task over: roll back and stop."""


async def _release(ctx: TaskContext, defer: timedelta | None = None) -> TaskKey | None:
    async with ctx.sessions() as session:
        key = await task_store.release(session, ctx.held, defer=defer)
        await session.commit()
    return key


async def _fail(ctx: TaskContext, error: Exception) -> None:
    key, runtime = ctx.key, ctx.runtime
    fatal = isinstance(error, Fatal)
    code = error.code if fatal else "timeout" if isinstance(error, TimeoutError) else "error"
    logger.warning("%s/%s/%s failed (%s)", key.search_id, key.lead_id, key.stage, code, exc_info=error)
    async with ctx.sessions() as session:
        failure = await task_store.fail(
            session,
            ctx.held,
            error_code=code,
            error_message=(str(error) or type(error).__name__)[:_ERROR_MESSAGE_CHARS],
            retryable=not fatal,
            delay=runtime.retry_delay,
            successors=failure_successors(key),
        )
        await session.commit()
    if failure.outcome == "retry" and failure.resend:
        await _guarded("resend", key, runtime.send([failure.resend]))
    elif failure.outcome == "failed":
        counts = {f"{stage_kind(key.stage)}_failed": 1} if key.lead_id else {}
        await _after_commit(ctx, failure.queued, failure.pending, counts)


async def _finish(ctx: TaskContext, outcome: Done | Settled) -> None:
    session = ctx.session
    if isinstance(outcome, Settled):
        await session.commit()
        await _guarded("send", ctx.key, ctx.runtime.send(outcome.send))
        await _after_commit(ctx, (), (), {})
        return
    completion = await task_store.complete(session, ctx.held, result=outcome.result, successors=outcome.successors)
    if not completion.won:
        await session.rollback()
        return
    await session.commit()
    kind = stage_kind(ctx.key.stage)
    counts = dict(outcome.counts) | ({f"{kind}_done": 1} if kind in _COUNTED else {})
    await _after_commit(ctx, completion.queued, completion.pending, counts)
    if outcome.then:
        await _guarded("then", ctx.key, outcome.then())


async def _run_claimed(ctx: TaskContext, body: Body, spec: StageSpec) -> None:
    session = ctx.session
    try:
        if ctx.key.stage != FINALIZE and await _cancel_requested(ctx.runtime, ctx.search_id):
            await task_store.cancel(session, ctx.held)
            outcome: Done | Settled = Settled()
        else:
            outcome = await _work(ctx, body, spec)
        await _finish(ctx, outcome)
    except asyncio.CancelledError:
        # The stop grace period ran out: the lease expires now, so the reconciler re-sends at once.
        with contextlib.suppress(Exception):
            await session.rollback()
        await _release(ctx)
        raise
    except LeaseLost:
        await session.rollback()
    except Defer as deferred:
        await session.rollback()
        resend = await _release(ctx, defer=deferred.delay)
        if resend:
            await _guarded("resend", ctx.key, ctx.runtime.send([resend]))
    except Exception as error:
        with contextlib.suppress(Exception):
            await session.rollback()
        await _fail(ctx, error)


async def run_stage(
    task: TaskMessage, body: Body, *, sessions: Sessions | None = None, spec: StageSpec | None = None
) -> None:
    """Claim the task the message points at and run `body` for it. No row to claim: nothing to do."""
    runtime = get_runtime()
    # Every transaction of the task is scoped to the message's org, which row-level security reads.
    # A message naming the wrong org finds no row to claim.
    sessions = org_sessions(sessions or runtime.sessions, task.org_id)
    spec = spec or stage_spec(task.stage)
    async with sessions() as session:
        held = await task_store.claim(
            session,
            search_id=task.search_id,
            stage=task.stage,
            lead_id=task.lead_id,
            worker=runtime.worker,
            lease=spec.lease,
        )
        await session.commit()
        if held is None:
            return
        ctx = TaskContext(runtime=runtime, sessions=sessions, session=session, held=held)
        try:
            await _run_claimed(ctx, body, spec)
        finally:
            for leave in ctx.on_exit:
                await _guarded("cleanup", held.key, leave())
