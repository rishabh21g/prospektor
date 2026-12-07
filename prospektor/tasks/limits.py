"""What keeps a worker inside a provider's limits: the fleet-wide token bucket, the calls in flight
per process, and the circuit flag of a refused platform credential.
"""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

from prospektor.core.ratelimit import Bucket, Rate, RateLimiter, source_bucket_key
from prospektor.storage.redis import Coordination

logger = logging.getLogger(__name__)

CIRCUIT_TTL_MS = 60_000
MAX_WAIT_S = 30.0
BUSY_DELAY = timedelta(seconds=15)
_REASON_CHARS = 200


class Busy(Exception):
    """No token could be had in time, or the bucket could not be read: put the task back for `delay`."""

    def __init__(self, source: str, delay: timedelta = BUSY_DELAY):
        super().__init__(f"{source} is at its rate limit")
        self.delay = delay


def circuit_key(source: str) -> str:
    return f"pk:cb:{source}"


class ProviderGate:
    """One provider's calls from this process. The bucket fails closed: overrunning a limit can lose a key."""

    def __init__(
        self,
        source: str,
        limiter: RateLimiter,
        *,
        per_second: float,
        concurrency: int,
        max_wait_s: float = MAX_WAIT_S,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.source = source
        self._limiter = limiter
        self._bucket = Bucket(source_bucket_key(source), Rate(per_second, max(1, round(per_second))))
        self._in_flight = asyncio.Semaphore(concurrency)
        self._max_wait_s = max_wait_s
        self._sleep = sleep

    async def _token(self) -> None:
        waited = 0.0
        while True:
            try:
                decision = await self._limiter.take([self._bucket])
            except Exception:
                logger.warning("the %s bucket could not be read; the call is put off", self.source, exc_info=True)
                raise Busy(self.source) from None
            if decision.allowed:
                return
            wait = max(decision.retry_after_ms, 1) / 1000
            if waited + wait > self._max_wait_s:
                raise Busy(self.source)
            await self._sleep(wait)
            waited += wait

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Hold one of the process's calls in flight, with a token taken. Raises Busy."""
        async with self._in_flight:
            await self._token()
            yield


class Circuit:
    """`pk:cb:{source}`: a platform credential was refused, so no worker calls the source for 60 s."""

    def __init__(self, keys: Coordination, ttl_ms: int = CIRCUIT_TTL_MS):
        self._keys = keys
        self._ttl_ms = ttl_ms

    async def open(self, source: str, reason: str) -> None:
        # This is the platform alert until metrics exist.
        logger.error("%s refused the platform credential (%s): its step is off for 60 s", source, reason)
        try:
            await self._keys.put(circuit_key(source), reason[:_REASON_CHARS] or "refused", self._ttl_ms)
        except Exception:
            logger.warning("the circuit flag of %s could not be set", source, exc_info=True)

    async def reason(self, source: str) -> str | None:
        """Why the source is off, or None. Unreadable reads as closed: the call itself will tell."""
        try:
            return await self._keys.get(circuit_key(source))
        except Exception:
            return None
