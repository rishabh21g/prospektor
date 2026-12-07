"""Delayed delivery: a sorted set per queue, moved onto the stream when due.

The stream broker cannot delay a message, and Taskiq's schedule source fires twice with two
scheduler processes. `promote_due` is one Lua call, so any number of processes may run it and each
message moves exactly once.
"""

import time
from collections.abc import Sequence

from taskiq.message import BrokerMessage

from prospektor.tasks import brokers
from prospektor.tasks.queues import queue_spec

# Redis keeps nothing without a TTL; a delay is seconds, so a day is ample.
_KEY_TTL_S = 24 * 60 * 60

# KEYS: delayed set, stream. ARGV: now in ms, batch size, stream maxlen.
_PROMOTE = """
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, ARGV[2])
for _, data in ipairs(due) do
    redis.call('XADD', KEYS[2], 'MAXLEN', '~', ARGV[3], '*', 'data', data)
    redis.call('ZREM', KEYS[1], data)
end
return #due
"""


async def hold(queue: str, messages: Sequence[BrokerMessage], delay: float) -> None:
    """Keep `messages` back for `delay` seconds."""
    if not messages:
        return
    due_at = time.time() + delay
    if brokers.in_memory():
        brokers.held_in_memory.setdefault(queue, []).extend((due_at, m) for m in messages)
        return
    spec = queue_spec(queue)
    due_ms = int(due_at * 1000)
    async with brokers.connection(queue) as redis, redis.pipeline() as pipe:
        pipe.zadd(spec.delayed_key, {message.message: due_ms for message in messages})
        pipe.expire(spec.delayed_key, _KEY_TTL_S)
        await pipe.execute()


async def promote_due(queue: str, *, now: float | None = None, batch: int = 500) -> int:
    """Send the messages of `queue` whose delay has passed. Returns how many were sent."""
    now = time.time() if now is None else now
    if brokers.in_memory():
        return await _promote_memory(queue, now)
    spec = queue_spec(queue)
    async with brokers.connection(queue) as redis:
        return await redis.eval(  # type: ignore[no-any-return, misc]
            _PROMOTE, 2, spec.delayed_key, spec.stream, int(now * 1000), batch, spec.maxlen
        )


async def _promote_memory(queue: str, now: float) -> int:
    # Taken out of the held list before the first await, so a concurrent call cannot resend.
    held = brokers.held_in_memory.get(queue, [])
    due = [message for due_at, message in held if due_at <= now]
    brokers.held_in_memory[queue] = [entry for entry in held if entry[0] > now]
    await brokers.send_many(queue, due)
    return len(due)
