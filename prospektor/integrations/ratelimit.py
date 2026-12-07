"""Fixed-window budgets on a vendor account: a request is counted before it leaves.

One counter per `(provider, account, bucket, window)`, shared by every worker, so two connections to
one vendor account draw on one budget. A window opens with its first request and closes when its
time is up, which is how Apollo counts. A request that finds a window full is not sent.

Only fixed windows are counted here. A rolling limit (HubSpot's ten seconds) is still left to the
vendor's own `429`.
"""

import logging
import math
import os
import time
from collections.abc import Callable, Sequence
from typing import Any, Protocol

import httpx
from redis.asyncio import Redis

from prospektor.integrations.provider import ProviderError, RateLimit

logger = logging.getLogger(__name__)

HEADROOM_ENV = "PROSPEKTOR_SYNC_RATE_HEADROOM"
DEFAULT_HEADROOM = 0.8
# A full window this short is waited out by the queue; a longer one pauses the run.
SHORT_WAIT_S = 120
# The limiter could not be read: the request is put off, never sent uncounted.
UNREADABLE_RETRY_S = 15.0

Window = tuple[str, int, int]  # key, the most requests it may count, seconds it lasts

# KEYS: the window counters. ARGV: `limit`, `window in ms` for each key.
# Returns 0 when every window had room (and counts the request in each), else the ms until the
# first full window closes. A refused request is counted nowhere.
FIXED_WINDOWS = """
for i, key in ipairs(KEYS) do
  local count = tonumber(redis.call('GET', key) or '0')
  if count >= tonumber(ARGV[2 * i - 1]) then
    local left = redis.call('PTTL', key)
    if left > 0 then
      return left
    end
    redis.call('DEL', key)
  end
end
for i, key in ipairs(KEYS) do
  if redis.call('INCR', key) == 1 then
    redis.call('PEXPIRE', key, ARGV[2 * i])
  end
end
return 0
"""


def window_key(provider: str, account_id: str, limit: RateLimit) -> str:
    """`pk:cnt:{name}:{id}:{window}`: the vendor account, not the connection row."""
    return f"pk:cnt:vendor.{provider}.{limit.bucket}:{account_id}:{limit.window_seconds}s"


class Windows(Protocol):
    async def take(self, windows: Sequence[Window]) -> float:
        """Count one request in every window, or in none. Returns 0, or the seconds until there is room."""
        ...


class RedisWindows:
    def __init__(self, redis: Redis):
        self._script = redis.register_script(FIXED_WINDOWS)

    async def take(self, windows: Sequence[Window]) -> float:
        args: list[int] = []
        for _, limit, seconds in windows:
            args += [limit, seconds * 1000]
        return int(await self._script(keys=[key for key, _, _ in windows], args=args)) / 1000


class MemoryWindows:
    """The script's arithmetic in one process, for tests and a worker with no Redis."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._open: dict[str, tuple[int, float]] = {}  # key -> count, when the window closes

    async def take(self, windows: Sequence[Window]) -> float:
        now = self._clock()
        for key, limit, _ in windows:
            count, closes = self._open.get(key, (0, 0.0))
            if closes > now and count >= limit:
                return closes - now
        for key, _, seconds in windows:
            count, closes = self._open.get(key, (0, 0.0))
            self._open[key] = (count + 1, closes) if closes > now else (1, now + seconds)
        return 0.0


def headroom(env: Any = None) -> float:
    """The share of each vendor limit the limiter allows."""
    env = os.environ if env is None else env
    try:
        share = float(env.get(HEADROOM_ENV) or DEFAULT_HEADROOM)
    except ValueError:
        return DEFAULT_HEADROOM
    return share if 0 < share <= 1 else DEFAULT_HEADROOM


def limits_of(provider: Any, settings: dict[str, Any]) -> tuple[RateLimit, ...]:
    """The provider's limits for this connection: by its plan where the provider knows plans."""
    by_settings = getattr(provider, "limits_for", None)
    return tuple(by_settings(settings) if by_settings is not None else provider.limits)


class VendorLimiter:
    """Counts every request of a connection's client against its account's fixed windows."""

    def __init__(self, windows: Windows, share: float = DEFAULT_HEADROOM):
        self._windows = windows
        self._share = share

    def _allowed(self, limit: RateLimit) -> int:
        return max(1, math.floor(limit.max_requests * self._share))

    async def take(self, provider: str, account_id: str, limits: Sequence[RateLimit]) -> None:
        """Count one request. Raises ProviderError, with `unsent`, when a window is full."""
        fixed = [limit for limit in limits if not limit.rolling]
        if not fixed:
            return
        # Shortest first, so the wait reported is the first one that would end.
        fixed.sort(key=lambda limit: limit.window_seconds)
        windows = [(window_key(provider, account_id, limit), self._allowed(limit), limit.window_seconds) for limit in fixed]
        try:
            wait = await self._windows.take(windows)
        except Exception:
            logger.warning("the windows of %s could not be read; the request is put off", provider, exc_info=True)
            raise ProviderError("rate_limited", "The request budget could not be read.", retry_after=UNREADABLE_RETRY_S, unsent=True) from None
        if wait > 0:
            raise full_window(provider.capitalize(), wait)

    def guard(self, http: httpx.AsyncClient, provider: Any, account_id: str | None, settings: dict[str, Any]) -> None:
        """Make `http` ask before each request. A provider may sort its requests into buckets (`bucket_of`)."""
        limits = limits_of(provider, settings)
        if not account_id or not any(not limit.rolling for limit in limits):
            return
        bucket_of = getattr(provider, "bucket_of", None)

        async def count(request: httpx.Request) -> None:
            bucket = bucket_of(request) if bucket_of is not None else None
            mine = [limit for limit in limits if bucket is None or limit.bucket == bucket]
            await self.take(provider.name, account_id, mine)

        http.event_hooks["request"] = [*http.event_hooks.get("request", []), count]


def full_window(tool: str, wait: float) -> ProviderError:
    """A limit that is used up, local or the vendor's own: a short wait, or a pause until it resets."""
    seconds = math.ceil(wait)
    if seconds <= SHORT_WAIT_S:
        return ProviderError("rate_limited", f"{tool} is limiting requests.", retry_after=seconds, unsent=True)
    return ProviderError("quota_exhausted", f"{tool}'s request limit is used up for now.", retry_after=seconds, unsent=True)


def from_environment() -> VendorLimiter:
    """The worker's limiter: Redis, so every worker counts in the same windows."""
    from prospektor.storage.redis import get_redis

    return VendorLimiter(RedisWindows(get_redis()), headroom())
