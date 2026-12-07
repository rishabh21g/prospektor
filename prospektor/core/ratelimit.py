"""Token buckets: one atomic Lua script on Redis, and the same contract in memory.

A take names every bucket a request must pass, narrowest first. Either all of them give a token or
none does, so a refused request consumes nothing. Time is Redis's own clock, and
the wait is rounded up so a caller that waits exactly that long succeeds.
"""

import logging
import math
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

MIN_TTL_MS = 60_000
# Float refill arithmetic may land a hair under a whole token; this keeps "wait retry_after" exact.
_EPSILON = 1e-9

# KEYS: the bucket hashes. ARGV[1]: cost; then `rate per second`, `burst` for each key.
# Returns {allowed, refused index (1-based, 0 if none), retry_after_ms, then remaining, reset_ms per key}.
TOKEN_BUCKETS = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local cost = tonumber(ARGV[1])
local state = {}
local refused = 0
local retry = 0
for i, key in ipairs(KEYS) do
  local rate = tonumber(ARGV[2 * i])
  local burst = tonumber(ARGV[2 * i + 1])
  local data = redis.call('HMGET', key, 'tokens', 'ts')
  local tokens = tonumber(data[1])
  local ts = tonumber(data[2])
  if tokens == nil or ts == nil then
    tokens = burst
    ts = now
  end
  tokens = math.min(burst, tokens + math.max(0, now - ts) * rate / 1000)
  state[i] = {tokens, rate, burst}
  if refused == 0 and tokens + 1e-9 < cost then
    refused = i
    retry = math.ceil((cost - tokens) * 1000 / rate)
  end
end
local out = {refused == 0 and 1 or 0, refused, retry}
for i, key in ipairs(KEYS) do
  local tokens, rate, burst = state[i][1], state[i][2], state[i][3]
  if refused == 0 then
    tokens = math.max(0, tokens - cost)
  end
  redis.call('HSET', key, 'tokens', string.format('%.9f', tokens), 'ts', now)
  redis.call('PEXPIRE', key, math.max(60000, math.ceil(2000 * burst / rate)))
  out[#out + 1] = math.floor(tokens + 1e-9)
  out[#out + 1] = math.ceil((burst - tokens) * 1000 / rate)
end
return out
"""


@dataclass(frozen=True)
class Rate:
    per_second: float
    burst: int

    def __post_init__(self) -> None:
        if self.per_second <= 0 or self.burst < 1:
            raise ValueError("A rate needs a positive refill and a burst of at least 1.")

    @classmethod
    def per_minute(cls, rate: float, burst: int) -> "Rate":
        return cls(rate / 60, burst)

    @classmethod
    def parse(cls, text: str) -> "Rate":
        """`rate_per_minute/burst`, the form of `PROSPEKTOR_RL_<CLASS>_<SCOPE>`."""
        rate, separator, burst = text.partition("/")
        if not separator:
            raise ValueError(f"{text!r} is not `rate_per_minute/burst`.")
        return cls.per_minute(float(rate), int(burst))

    @property
    def minute_limit(self) -> int:
        return round(self.per_second * 60)


@dataclass(frozen=True)
class Bucket:
    key: str
    rate: Rate


@dataclass(frozen=True)
class BucketState:
    remaining: int  # whole tokens left
    reset_ms: int  # until the bucket is full again


@dataclass(frozen=True)
class Decision:
    allowed: bool
    refused: int | None  # index of the first bucket that refused
    retry_after_ms: int
    states: tuple[BucketState, ...]

    @property
    def retry_after_seconds(self) -> int:
        return math.ceil(self.retry_after_ms / 1000)

    def tightest(self) -> int:
        """Index of the bucket a client should hear about: the refusing one, else the fewest tokens left."""
        if self.refused is not None:
            return self.refused
        return min(range(len(self.states)), key=lambda index: self.states[index].remaining)


class RateLimiter(Protocol):
    async def take(self, buckets: Sequence[Bucket], cost: int = 1) -> Decision:
        """Take `cost` tokens from every bucket, or from none if one refuses."""
        ...


def api_bucket_key(limit_class: str, scope: str, subject: str) -> str:
    """`scope` is `key`, `user`, `org` or `ip`."""
    return f"pk:rl:api:{limit_class}:{scope}:{subject}"


def source_bucket_key(source: str, connection_id: str | None = None) -> str:
    """One bucket for the fleet on a platform key; one per org credential otherwise."""
    return f"pk:rl:source:{source}:{connection_id}" if connection_id else f"pk:rl:source:{source}"


def _allow_all(count: int) -> Decision:
    return Decision(True, None, 0, tuple(BucketState(0, 0) for _ in range(count)))


class RedisRateLimiter:
    """Raises `RedisError` when Redis cannot answer: the caller chooses to fail open or closed."""

    def __init__(self, redis: Redis):
        self._redis = redis
        self._script = redis.register_script(TOKEN_BUCKETS)

    async def take(self, buckets: Sequence[Bucket], cost: int = 1) -> Decision:
        if not buckets:
            return _allow_all(0)
        args: list[float | int] = [cost]
        for bucket in buckets:
            args += [bucket.rate.per_second, bucket.rate.burst]
        reply = await self._script(keys=[bucket.key for bucket in buckets], args=args)
        allowed, refused, retry_ms, *rest = (int(value) for value in reply)
        states = tuple(BucketState(rest[i], rest[i + 1]) for i in range(0, len(rest), 2))
        return Decision(bool(allowed), refused - 1 if refused else None, retry_ms, states)

    async def self_check(self) -> None:
        """Run the script once at start: one that fails to load would look like an empty bucket."""
        key = f"pk:rl:selfcheck:{uuid.uuid4().hex}"
        try:
            decision = await self.take([Bucket(key, Rate(1, 1))])
        finally:
            await self._redis.delete(key)
        if not decision.allowed:
            raise RuntimeError("The token-bucket script refused a fresh bucket.")


class MemoryRateLimiter:
    """The script's arithmetic in one process. `take` never awaits, so it is atomic on one event loop."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}

    async def take(self, buckets: Sequence[Bucket], cost: int = 1) -> Decision:
        now = self._clock() * 1000
        levels: list[float] = []
        refused: int | None = None
        retry_ms = 0
        for index, bucket in enumerate(buckets):
            tokens, ts = self._buckets.get(bucket.key, (float(bucket.rate.burst), now))
            tokens = min(bucket.rate.burst, tokens + max(0.0, now - ts) * bucket.rate.per_second / 1000)
            levels.append(tokens)
            if refused is None and tokens + _EPSILON < cost:
                refused = index
                retry_ms = math.ceil((cost - tokens) * 1000 / bucket.rate.per_second)
        states = []
        for bucket, tokens in zip(buckets, levels, strict=True):
            if refused is None:
                tokens = max(0.0, tokens - cost)
            self._buckets[bucket.key] = (tokens, now)
            reset_ms = math.ceil((bucket.rate.burst - tokens) * 1000 / bucket.rate.per_second)
            states.append(BucketState(math.floor(tokens + _EPSILON), reset_ms))
        self._forget_full(now)
        return Decision(refused is None, refused, retry_ms, tuple(states))

    def _forget_full(self, now: float, ceiling: int = 50_000) -> None:
        """Bound the map: a bucket untouched for its TTL is full again, which is what a missing key means."""
        if len(self._buckets) <= ceiling:
            return
        self._buckets = {key: (tokens, ts) for key, (tokens, ts) in self._buckets.items() if now - ts < MIN_TTL_MS}


class FallbackRateLimiter:
    """Redis first; when it cannot answer, the in-process floor at the same rates."""

    def __init__(self, primary: RateLimiter, floor: RateLimiter | None = None):
        self._primary = primary
        self._floor = floor or MemoryRateLimiter()
        self.fallbacks = 0

    async def take(self, buckets: Sequence[Bucket], cost: int = 1) -> Decision:
        try:
            return await self._primary.take(buckets, cost)
        except (RedisError, OSError, TimeoutError):
            self.fallbacks += 1
            logger.warning("Rate limiter unavailable; using the in-process floor", exc_info=True)
            return await self._floor.take(buckets, cost)
