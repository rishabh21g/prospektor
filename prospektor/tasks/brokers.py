"""Broker construction and delivery: one Redis stream broker per queue, or in memory for tests.

Why delivery is ours and not the library's:
Taskiq acknowledges and drops a message whose task name it does not know. Every name is
therefore routed to `_deliver`, which acknowledges by hand, so an unknown name stays pending
for a newer worker.
"""

import asyncio
import logging
import os
import threading
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import ValidationError
from redis.asyncio import Redis
from taskiq import AsyncBroker, Context, InMemoryBroker, TaskiqDepends
from taskiq.message import BrokerMessage
from taskiq_redis import RedisStreamBroker

from prospektor.tasks import registry
from prospektor.tasks.queues import CONSUMER_GROUP, queue_spec

logger = logging.getLogger(__name__)

_DELIVER = "pk.deliver"

_mode: Literal["redis", "memory"] = "redis"
_senders: dict[str, AsyncBroker] = {}
_senders_lock = threading.Lock()  # first use may come from several threads at once
# In-memory deliveries run at once; this bounds how many handlers a bulk send starts together.
_MEMORY_SEND_LIMIT = 32
_in_flight: set[asyncio.Task[Any]] = set()
# Delayed messages of the in-memory mode, per queue: (due time, message).
held_in_memory: dict[str, list[tuple[float, BrokerMessage]]] = {}


class TasksNotConfiguredError(RuntimeError):
    pass


def redis_url() -> str:
    url = os.environ.get("PROSPEKTOR_REDIS_URL")
    if not url:
        raise TasksNotConfiguredError("PROSPEKTOR_REDIS_URL is not set")
    return url


async def _deliver(message: dict[str, Any], context: Context = TaskiqDepends()) -> None:
    """Run the handler registered for this message's task name, then acknowledge."""
    name = context.message.task_name
    entry = registry.registered(name)
    if entry is None:
        logger.warning("task %s is not known to this worker; left unacknowledged", name)
        return
    try:
        parsed = entry.message_type.model_validate(message)
    except ValidationError:
        logger.warning("task %s has a message this worker cannot read; left unacknowledged", name)
        return

    current = asyncio.current_task()
    _in_flight.add(current)
    try:
        await entry.handler(parsed)
    except Exception:
        # A failed task is recorded in Postgres and re-sent from there, not redelivered.
        await _acknowledge(context)
        raise
    finally:
        _in_flight.discard(current)
    await _acknowledge(context)


async def _acknowledge(context: Context) -> None:
    if context.is_ackable:
        await context.ack()


async def cancel_in_flight() -> None:
    """Cancel handlers still running after the stop grace period. They stay unacknowledged."""
    unfinished = list(_in_flight)
    for running in unfinished:
        running.cancel()
    await asyncio.gather(*unfinished, return_exceptions=True)


class _RoutesEveryName:
    def find_task(self, task_name: str) -> Any:
        return self._deliver_task  # type: ignore[attr-defined]


class _StreamBroker(_RoutesEveryName, RedisStreamBroker):
    pass


class _MemoryBroker(_RoutesEveryName, InMemoryBroker):
    async def kick(self, message: BrokerMessage) -> None:
        # Nothing can pick the message up later in memory, so a missing handler is an error.
        if registry.registered(message.task_name) is None:
            raise registry.UnknownTaskError(f"no handler registered for task {message.task_name!r}")
        await super().kick(message)


def build_broker(queue: str, *, read_ahead: int | None = None) -> AsyncBroker:
    """A new broker for `queue`. Workers pass `read_ahead`, the messages fetched per read."""
    spec = queue_spec(queue)
    broker: AsyncBroker
    if _mode == "memory":
        broker = _MemoryBroker(await_inplace=True)
    else:
        broker = _StreamBroker(
            url=redis_url(),
            queue_name=spec.stream,
            consumer_group_name=CONSUMER_GROUP,
            # The group starts at the first entry, so messages sent before any worker
            # existed are delivered. The library default "$" skips them.
            consumer_id="0",
            maxlen=spec.maxlen,
            idle_timeout=spec.idle_timeout_s * 1000,
            xread_count=read_ahead,
        )
    broker._deliver_task = broker.register_task(_deliver, task_name=_DELIVER)  # type: ignore[attr-defined]
    return broker


def broker_for(queue: str) -> AsyncBroker:
    """The cached broker used to send to `queue`."""
    with _senders_lock:
        if queue not in _senders:
            _senders[queue] = build_broker(queue)
        return _senders[queue]


def connection(queue: str) -> Redis:
    """A Redis client on the sending broker's pool. Redis mode only."""
    return Redis(connection_pool=broker_for(queue).connection_pool)  # type: ignore[attr-defined]


async def send_many(queue: str, messages: Sequence[BrokerMessage]) -> None:
    """Put `messages` on `queue`: one round trip to Redis, or concurrent delivery in memory."""
    if not messages:
        return
    broker = broker_for(queue)
    if len(messages) == 1:
        await broker.kick(messages[0])
    elif _mode == "memory":
        await _kick_bounded(broker, messages)
    else:
        spec = queue_spec(queue)
        # The entry shape is the stream broker's own: one field, `data`.
        async with connection(queue) as redis, redis.pipeline(transaction=False) as pipe:
            for message in messages:
                pipe.xadd(spec.stream, {b"data": message.message}, maxlen=spec.maxlen)
            await pipe.execute()


async def _kick_bounded(broker: AsyncBroker, messages: Sequence[BrokerMessage]) -> None:
    limit = asyncio.Semaphore(_MEMORY_SEND_LIMIT)

    async def kick(message: BrokerMessage) -> None:
        async with limit:
            await broker.kick(message)

    async with asyncio.TaskGroup() as group:
        for message in messages:
            group.create_task(kick(message))


def use_in_memory() -> None:
    """Deliver in this process, with no Redis: `enqueue` runs the handler before it returns."""
    _switch("memory")


def use_redis() -> None:
    _switch("redis")


def in_memory() -> bool:
    return _mode == "memory"


def _switch(mode: Literal["redis", "memory"]) -> None:
    global _mode
    with _senders_lock:
        _mode = mode
        _senders.clear()
        held_in_memory.clear()


async def shutdown() -> None:
    """Close the cached sending brokers."""
    with _senders_lock:
        closing = list(_senders.values())
        _senders.clear()
    await asyncio.gather(*(broker.shutdown() for broker in closing))
