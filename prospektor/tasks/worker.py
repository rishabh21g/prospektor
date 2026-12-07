"""`prospektor-worker --queues search`: consume one or more queues in one process.

On SIGTERM or SIGINT the worker stops reading, lets running handlers finish for the grace
period, cancels the rest (their messages stay unacknowledged) and exits.
"""

import argparse
import asyncio
import contextlib
import importlib
import logging
import os
import signal
from collections.abc import Sequence

from taskiq import AcknowledgeType, AsyncBroker
from taskiq.receiver import Receiver

from prospektor.tasks import brokers
from prospektor.tasks.delayed import promote_due
from prospektor.tasks.logs import configure_logging
from prospektor.tasks.queues import queue_spec

logger = logging.getLogger(__name__)

# The concurrency variable and its default, per queue.
_CONCURRENCY: dict[str, tuple[str, int]] = {
    "search": ("PROSPEKTOR_WORKER_CONCURRENCY", 16),
    "enrich": ("PROSPEKTOR_WORKER_CONCURRENCY", 16),
    "sync": ("PROSPEKTOR_SYNC_CONCURRENCY", 4),
    "crawl": ("PROSPEKTOR_CRAWL_CONCURRENCY", 20),
    "browser": ("PROSPEKTOR_CRAWL_BROWSER_PAGES", 2),
    "scheduled": ("PROSPEKTOR_SCHEDULED_CONCURRENCY", 2),
}
_GRACE_VARIABLE, _GRACE_DEFAULT_S = "PROSPEKTOR_WORKER_GRACE_S", 30.0
_PROMOTE_INTERVAL_S = 1.0


def concurrency_for(queue: str) -> int:
    """Tasks in flight per process for `queue`."""
    variable, default = _CONCURRENCY[queue_spec(queue).name]
    return int(os.environ.get(variable, default))


def grace_seconds() -> float:
    return float(os.environ.get(_GRACE_VARIABLE, _GRACE_DEFAULT_S))


async def run_worker(
    queues: Sequence[str],
    *,
    modules: Sequence[str] = (),
    stop: asyncio.Event | None = None,
) -> None:
    """Consume `queues` until `stop` is set. `modules` are imported so their handlers register."""
    for module in modules:
        importlib.import_module(module)
    stop = stop or asyncio.Event()
    grace = grace_seconds()
    listeners = [build_broker_and_receiver(queue, grace) for queue in queues]
    promoter = asyncio.create_task(_promote_until(queues, stop))
    try:
        await asyncio.gather(*(receiver.listen(stop) for _, receiver in listeners))
        await brokers.cancel_in_flight()
    finally:
        promoter.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await promoter
        await asyncio.gather(*(broker.shutdown() for broker, _ in listeners), brokers.shutdown())


def build_broker_and_receiver(queue: str, grace: float) -> tuple[AsyncBroker, Receiver]:
    limit = concurrency_for(queue)
    # Read-ahead equals the limit: a message waiting in this process is invisible to others.
    broker = brokers.build_broker(queue, read_ahead=limit)
    broker.is_worker_process = True
    receiver = Receiver(
        broker,
        max_async_tasks=limit,
        ack_type=AcknowledgeType.MANUAL,
        wait_tasks_timeout=grace,
    )
    return broker, receiver


async def _promote_until(queues: Sequence[str], stop: asyncio.Event) -> None:
    while not stop.is_set():
        results = await asyncio.gather(*map(promote_due, queues), return_exceptions=True)
        for queue, result in zip(queues, results, strict=True):
            if isinstance(result, BaseException):
                logger.error("could not promote delayed messages of %s", queue, exc_info=result)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), _PROMOTE_INTERVAL_S)


async def _run_until_signalled(queues: Sequence[str], modules: Sequence[str]) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run_worker(queues, modules=modules, stop=stop)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="prospektor-worker")
    parser.add_argument("--queues", required=True, help="comma-separated, e.g. enrich,sync")
    parser.add_argument(
        "--module", action="append", default=[], help="module whose handlers to register"
    )
    args = parser.parse_args(argv)
    queues = [name.strip() for name in args.queues.split(",") if name.strip()]
    for queue in queues:
        queue_spec(queue)
    configure_logging()
    asyncio.run(_run_until_signalled(queues, args.module))


if __name__ == "__main__":
    main()
