"""Redis outside the queue: the shared client, key names used by more than one service, and
the owner-checked locks. `MemoryCoordination` is the same contract for tests.
"""

import os
import socket
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Protocol

from redis.asyncio import Redis

CANCEL_TTL_MS = 24 * 60 * 60 * 1000
HEARTBEAT_TTL_MS = 60 * 1000

# `release`: a holder whose lock expired cannot delete its successor's.
_RELEASE = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end return 0"
_RENEW = "if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('PEXPIRE', KEYS[1], ARGV[2]) end return 0"


def cancel_key(search_id: str) -> str:
    """`keep` or `discard`; running tasks read it between units of work."""
    return f"pk:srch:{search_id}:cancel"


def heartbeat_key(host: str) -> str:
    """Written by a service's loop; its container's health check reads it."""
    return f"pk:hb:{host}"


def host_name() -> str:
    """The container's host name: the same for the service and its health-check process."""
    return socket.gethostname()


def redis_url() -> str:
    url = os.environ.get("PROSPEKTOR_REDIS_URL")
    if not url:
        raise RuntimeError("PROSPEKTOR_REDIS_URL is not set.")
    return url


@lru_cache
def get_redis() -> Redis:
    """The process-wide client. Create it inside the running event loop that will use it."""
    return Redis.from_url(redis_url(), decode_responses=True)


class Coordination(Protocol):
    """Owner-checked keys with expiry, and small values with expiry."""

    async def acquire(self, key: str, owner: str, ttl_ms: int) -> bool:
        """Set the key to `owner` only if it is absent. True when this call set it."""
        ...

    async def renew(self, key: str, owner: str, ttl_ms: int) -> bool:
        """Restart the expiry only if the key is still `owner`'s."""
        ...

    async def release(self, key: str, owner: str) -> bool:
        """Delete the key only if it is still `owner`'s."""
        ...

    async def get(self, key: str) -> str | None: ...

    async def put(self, key: str, value: str, ttl_ms: int) -> None: ...


class RedisCoordination:
    def __init__(self, redis: Redis):
        self._redis = redis
        self._release = redis.register_script(_RELEASE)
        self._renew = redis.register_script(_RENEW)

    async def acquire(self, key: str, owner: str, ttl_ms: int) -> bool:
        return bool(await self._redis.set(key, owner, nx=True, px=ttl_ms))

    async def renew(self, key: str, owner: str, ttl_ms: int) -> bool:
        return bool(await self._renew(keys=[key], args=[owner, ttl_ms]))

    async def release(self, key: str, owner: str) -> bool:
        return bool(await self._release(keys=[key], args=[owner]))

    async def get(self, key: str) -> str | None:
        value: str | None = await self._redis.get(key)
        return value

    async def put(self, key: str, value: str, ttl_ms: int) -> None:
        await self._redis.set(key, value, px=ttl_ms)


class MemoryCoordination:
    """In one process, each method is atomic because it never awaits."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._values: dict[str, tuple[str, float]] = {}

    async def acquire(self, key: str, owner: str, ttl_ms: int) -> bool:
        if self._live(key) is not None:
            return False
        await self.put(key, owner, ttl_ms)
        return True

    async def renew(self, key: str, owner: str, ttl_ms: int) -> bool:
        if self._live(key) != owner:
            return False
        await self.put(key, owner, ttl_ms)
        return True

    async def release(self, key: str, owner: str) -> bool:
        if self._live(key) != owner:
            return False
        del self._values[key]
        return True

    async def get(self, key: str) -> str | None:
        return self._live(key)

    async def put(self, key: str, value: str, ttl_ms: int) -> None:
        self._values[key] = (value, self._clock() + ttl_ms / 1000)

    def _live(self, key: str) -> str | None:
        value, expires = self._values.get(key, (None, 0.0))
        if value is None or expires <= self._clock():
            self._values.pop(key, None)
            return None
        return value
