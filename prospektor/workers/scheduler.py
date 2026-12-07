"""`prospektor-scheduler`: the clock and the `scheduled` consumer in one process.

The clock enqueues `scheduled.job` messages; the handler below runs them. `--healthcheck` is the
container's health check.
"""

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence

from prospektor import tasks
from prospektor.db import get_engine, get_session_factory
from prospektor.storage.redis import (
    HEARTBEAT_TTL_MS,
    Coordination,
    RedisCoordination,
    get_redis,
    heartbeat_key,
    host_name,
)
from prospektor.tasks.logs import configure_logging
from prospektor.workers.scheduler_clock import LEADER_KEY, Clock
from prospektor.workers.scheduler_jobs import (
    JOB_QUEUE,
    JOB_TASK,
    RECONCILE,
    JobContext,
    JobMessage,
    build_jobs,
    last_run_key,
    run_job,
)

logger = logging.getLogger(__name__)

HEARTBEAT_EVERY_S = 10
# The reconciler's last success may be this old before the container is unhealthy.
RECONCILE_MAX_AGE_S = 120

_context: JobContext | None = None


def use_context(context: JobContext | None) -> None:
    """What the job handler runs with. `main` and tests set it; None forgets it."""
    global _context
    _context = context


def _current_context() -> JobContext:
    if _context is None:
        use_context(JobContext(sessions=get_session_factory(), store=RedisCoordination(get_redis())))
    assert _context is not None
    return _context


@tasks.task(JOB_TASK, queue=JOB_QUEUE, message_type=JobMessage)
async def run_scheduled_job(message: JobMessage) -> None:
    job = build_jobs().get(message.job)
    if job is None:
        logger.error("job %s is not known to this scheduler; dropped", message.job)
        return
    await run_job(_current_context(), job, message.args)


async def enqueue_job(name: str) -> None:
    await tasks.enqueue(JOB_QUEUE, JOB_TASK, JobMessage(job=name))


async def beat(store: Coordination, stop: asyncio.Event, host: str | None = None) -> None:
    """Refresh this container's heartbeat key until `stop`."""
    key = heartbeat_key(host or host_name())
    while not stop.is_set():
        try:
            await store.put(key, str(time.time()), HEARTBEAT_TTL_MS)
        except Exception:
            logger.exception("could not write the heartbeat")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), HEARTBEAT_EVERY_S)


async def healthy(store: Coordination, host: str, now: float, reconcile_interval_s: float = 30) -> bool:
    """This container's loop is alive, a clock holds the leader lock, and the reconciler ran lately."""
    heartbeat, leader, reconciled = await asyncio.gather(
        store.get(heartbeat_key(host)), store.get(LEADER_KEY), store.get(last_run_key(RECONCILE))
    )
    max_age = max(RECONCILE_MAX_AGE_S, 4 * reconcile_interval_s)
    return bool(heartbeat and leader and reconciled and now - float(reconciled) < max_age)


async def _until_first_ends(stop: asyncio.Event, parts: Sequence[Callable[[], Awaitable[None]]]) -> None:
    """Run the parts together; when one ends, for any reason, the others are told to stop."""

    async def run(part: Callable[[], Awaitable[None]]) -> None:
        try:
            await part()
        finally:
            stop.set()

    async with asyncio.TaskGroup() as group:
        for part in parts:
            group.create_task(run(part))


async def serve(stop: asyncio.Event | None = None) -> None:
    stop = stop or asyncio.Event()
    store = RedisCoordination(get_redis())
    use_context(JobContext(sessions=get_session_factory(), store=store))
    instance = f"{host_name()}:{uuid.uuid4().hex[:8]}"
    clock = Clock(store, list(build_jobs().values()), fire=enqueue_job, instance=instance)
    try:
        await _until_first_ends(
            stop,
            [
                lambda: clock.run(stop),
                lambda: beat(store, stop),
                lambda: tasks.run_worker([JOB_QUEUE], stop=stop),
            ],
        )
    finally:
        await asyncio.gather(get_engine().dispose(), get_redis().aclose(), return_exceptions=True)


async def _serve_until_signalled() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await serve(stop)


async def _check_health() -> bool:
    redis = get_redis()
    try:
        interval = build_jobs()[RECONCILE].interval_s
        return await healthy(RedisCoordination(redis), host_name(), time.time(), interval)
    finally:
        await redis.aclose()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="prospektor-scheduler")
    parser.add_argument("--healthcheck", action="store_true", help="exit 0 if this scheduler is healthy")
    args = parser.parse_args(argv)
    if args.healthcheck:
        sys.exit(0 if asyncio.run(_check_health()) else 1)
    configure_logging()
    asyncio.run(_serve_until_signalled())


if __name__ == "__main__":
    main()
