"""Verified webhook events between `api` and `sync.webhook`: 24 hours, each taken in once.

`pk:wh:seen:{provider}:{event_id}` is the replay guard and `pk:wh:body:{provider}:{event_id}` the event.
What is kept is the event as verified, ids only, not the request's body.
"""

import time
from typing import Protocol

from redis.asyncio import Redis

from prospektor.integrations.provider import InboundEvent

TTL_S = 24 * 60 * 60


class EventStore(Protocol):
    async def keep(self, provider: str, event: InboundEvent) -> bool:
        """Store the event. False when it was already taken in within the last 24 hours."""
        ...

    async def get(self, provider: str, event_id: str) -> InboundEvent | None: ...


class RedisEventStore:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def keep(self, provider: str, event: InboundEvent) -> bool:
        # The event first: once the guard is set, the task must be able to read what it guards.
        await self._redis.set(f"pk:wh:body:{provider}:{event.event_id}", event.model_dump_json(), ex=TTL_S)
        return bool(await self._redis.set(f"pk:wh:seen:{provider}:{event.event_id}", "1", nx=True, ex=TTL_S))

    async def get(self, provider: str, event_id: str) -> InboundEvent | None:
        stored = await self._redis.get(f"pk:wh:body:{provider}:{event_id}")
        return InboundEvent.model_validate_json(stored) if stored else None


class MemoryEventStore:
    """For tests and a single process without Redis."""

    def __init__(self) -> None:
        self._events: dict[tuple[str, str], tuple[float, InboundEvent]] = {}

    async def keep(self, provider: str, event: InboundEvent) -> bool:
        key = (provider, event.event_id)
        seen = key in self._events and self._events[key][0] > time.monotonic()
        if not seen:
            self._events[key] = (time.monotonic() + TTL_S, event)
        return not seen

    async def get(self, provider: str, event_id: str) -> InboundEvent | None:
        expires, event = self._events.get((provider, event_id), (0.0, None))
        return event if event is not None and expires > time.monotonic() else None
