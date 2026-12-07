"""The scheduler's clock: the one leader decides which jobs are due and puts them on `scheduled`.

Taskiq's scheduler has no leader lock and two of them fire every job twice,
so the loop is ours and only enqueues.
A job is due when its last successful run started an interval ago or more.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Sequence

from prospektor.storage.redis import Coordination
from prospektor.workers.scheduler_jobs import Job, last_run_key

logger = logging.getLogger(__name__)

LEADER_KEY = "pk:sched:leader"
LEADER_TTL_S = 30
LEADER_RENEW_S = 10
TICK_S = 1.0
# A job that has not succeeded is put on the queue again after this long, or its interval if shorter.
REFIRE_S = 60

Fire = Callable[[str], Awaitable[None]]


class Clock:
    def __init__(
        self,
        store: Coordination,
        jobs: Sequence[Job],
        *,
        fire: Fire,
        instance: str,
        now: Callable[[], float] = time.time,
    ):
        self._store = store
        self._jobs = list(jobs)
        self._fire = fire
        self._instance = instance
        self._now = now
        # Leadership is trusted until `_leader_until` and asked for again from `_renew_at`.
        self._leader_until = 0.0
        self._renew_at = 0.0
        self._not_before: dict[str, float] = {}

    @property
    def is_leader(self) -> bool:
        return self._now() < self._leader_until

    async def tick(self) -> list[str]:
        """Enqueue the jobs that are due, if this instance leads. Returns the names it put on the queue."""
        if not await self._lead():
            return []
        now = self._now()
        candidates = [job for job in self._jobs if self._not_before.get(job.name, 0.0) <= now]
        last_runs = await asyncio.gather(*(self._store.get(last_run_key(job.name)) for job in candidates))
        due = []
        for job, last_run in zip(candidates, last_runs, strict=True):
            next_at = float(last_run) + job.interval_s if last_run else 0.0
            if next_at > now:
                self._not_before[job.name] = next_at
            else:
                due.append(job)
        # The reads above awaited: a tick that was held up past the lock's life must not fire.
        if not due or not self.is_leader:
            return []
        results = await asyncio.gather(*(self._fire(job.name) for job in due), return_exceptions=True)
        fired = []
        for job, result in zip(due, results, strict=True):
            if isinstance(result, BaseException):
                logger.error("could not enqueue job %s; it stays due", job.name, exc_info=result)
                continue
            self._not_before[job.name] = now + min(job.interval_s, REFIRE_S)
            fired.append(job.name)
        return fired

    async def run(self, stop: asyncio.Event) -> None:
        """Tick every second until `stop`. Without Redis the clock pauses rather than run unlocked."""
        try:
            while not stop.is_set():
                try:
                    await self.tick()
                except Exception:
                    logger.exception("clock tick failed; paused until the leader lock can be held")
                    self._leader_until = self._renew_at = 0.0
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), TICK_S)
        finally:
            await self.resign()

    async def resign(self) -> None:
        """Give the lock up at once, so a restart or a standby does not wait for it to expire."""
        self._leader_until = self._renew_at = 0.0
        with contextlib.suppress(Exception):
            await self._store.release(LEADER_KEY, self._instance)

    async def _lead(self) -> bool:
        asked = self._now()
        if asked < self._renew_at:
            return True
        ttl_ms = LEADER_TTL_S * 1000
        held = await self._store.renew(LEADER_KEY, self._instance, ttl_ms) or await self._store.acquire(
            LEADER_KEY, self._instance, ttl_ms
        )
        if held and not self.is_leader:
            logger.info("scheduler %s leads the clock", self._instance)
        # Counted from before the call, so our belief ends no later than the key does.
        self._leader_until = asked + LEADER_TTL_S if held else 0.0
        self._renew_at = asked + LEADER_RENEW_S if held else 0.0
        return held
