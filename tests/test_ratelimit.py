"""Token buckets. The Redis tests run when `PROSPEKTOR_TEST_REDIS_URL` is set."""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from prospektor.core.ratelimit import (
    Bucket,
    FallbackRateLimiter,
    MemoryRateLimiter,
    Rate,
    RedisRateLimiter,
    api_bucket_key,
    source_bucket_key,
)

pytestmark = pytest.mark.asyncio

TEST_REDIS_ENV = "PROSPEKTOR_TEST_REDIS_URL"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


async def test_rate_parsing_and_key_names() -> None:
    rate = Rate.parse("300/100")
    assert (rate.per_second, rate.burst, rate.minute_limit) == (5.0, 100, 300)
    for bad in ("300", "x/1", "0/5", "10/0"):
        with pytest.raises(ValueError):
            Rate.parse(bad)
    assert api_bucket_key("read", "org", "org_1") == "pk:rl:api:read:org:org_1"
    assert source_bucket_key("nominatim") == "pk:rl:source:nominatim"
    assert source_bucket_key("google_places", "conn_1") == "pk:rl:source:google_places:conn_1"


async def test_burst_then_refusal_then_refill() -> None:
    clock = Clock()
    limiter = MemoryRateLimiter(clock)
    bucket = Bucket("b", Rate.per_minute(60, 3))  # one token a second

    decisions = [await limiter.take([bucket]) for _ in range(4)]
    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.states[0].remaining for d in decisions] == [2, 1, 0, 0]
    assert decisions[3].refused == 0
    assert decisions[3].retry_after_ms == 1000

    # A caller that waits exactly `retry_after` succeeds; one that comes a moment early does not.
    clock.now += 0.999
    assert not (await limiter.take([bucket])).allowed
    clock.now += 0.001
    assert (await limiter.take([bucket])).allowed

    clock.now += 60
    full = await limiter.take([bucket])
    assert full.states[0].remaining == 2  # capped at the burst, not 60 tokens
    assert full.states[0].reset_ms == 1000


async def test_a_refused_take_consumes_nothing_from_any_bucket() -> None:
    limiter = MemoryRateLimiter(Clock())
    narrow = Bucket("key", Rate.per_minute(60, 5))
    wide = Bucket("org", Rate.per_minute(60, 2))

    for _ in range(2):
        assert (await limiter.take([narrow, wide])).allowed
    refused = await limiter.take([narrow, wide])
    assert not refused.allowed
    assert refused.refused == 1
    assert refused.tightest() == 1
    # The key bucket was not charged for the request the org bucket refused.
    assert refused.states[0].remaining == 3
    assert (await limiter.take([narrow])).states[0].remaining == 2


async def test_the_first_refusing_bucket_decides() -> None:
    limiter = MemoryRateLimiter(Clock())
    first = Bucket("a", Rate.per_minute(6, 1))  # 10 s per token
    second = Bucket("b", Rate.per_minute(60, 1))
    assert (await limiter.take([first, second])).allowed

    refused = await limiter.take([first, second])
    assert refused.refused == 0
    assert refused.retry_after_seconds == 10


async def test_concurrent_takes_never_exceed_the_bucket() -> None:
    limiter = MemoryRateLimiter(Clock())
    bucket = Bucket("race", Rate.per_minute(1, 10))

    decisions = await asyncio.gather(*(limiter.take([bucket]) for _ in range(200)))

    assert sum(d.allowed for d in decisions) == 10


async def test_fallback_uses_the_in_process_floor_when_redis_cannot_answer() -> None:
    class Down:
        async def take(self, buckets, cost=1):
            raise RedisConnectionError("down")

    limiter = FallbackRateLimiter(Down(), MemoryRateLimiter(Clock()))
    bucket = Bucket("b", Rate.per_minute(60, 2))

    allowed = [(await limiter.take([bucket])).allowed for _ in range(3)]

    assert allowed == [True, True, False]  # not open: the floor still refuses
    assert limiter.fallbacks == 3


@pytest_asyncio.fixture
async def redis() -> AsyncIterator[Redis]:
    url = os.environ.get(TEST_REDIS_ENV)
    if not url:
        pytest.skip(f"{TEST_REDIS_ENV} is not set; Redis tests are skipped.")
    client = Redis.from_url(url, decode_responses=True)
    yield client
    await client.aclose()


@pytest_asyncio.fixture
async def prefix(redis: Redis) -> AsyncIterator[str]:
    """A throwaway key prefix, deleted afterwards."""
    name = f"pk:test:{uuid.uuid4().hex}"
    yield name
    keys = [key async for key in redis.scan_iter(match=f"{name}:*")]
    if keys:
        await redis.delete(*keys)


async def test_redis_script_matches_the_contract(redis: Redis, prefix: str) -> None:
    limiter = RedisRateLimiter(redis)
    await limiter.self_check()
    bucket = Bucket(f"{prefix}:b", Rate.per_minute(6, 3))  # 10 s per token: no refill during the test

    decisions = [await limiter.take([bucket]) for _ in range(4)]

    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.states[0].remaining for d in decisions] == [2, 1, 0, 0]
    assert 9000 < decisions[3].retry_after_ms <= 10_000
    assert decisions[3].retry_after_seconds == 10
    # Twice the time to refill from empty, and never under a minute.
    assert 59_000 < await redis.pttl(bucket.key) <= 60_000
    assert set(await redis.hkeys(bucket.key)) == {"tokens", "ts"}
    assert await redis.keys("pk:rl:selfcheck:*") == []


async def test_redis_refusal_consumes_nothing(redis: Redis, prefix: str) -> None:
    limiter = RedisRateLimiter(redis)
    narrow = Bucket(f"{prefix}:key", Rate.per_minute(6, 5))
    wide = Bucket(f"{prefix}:org", Rate.per_minute(6, 2))

    for _ in range(2):
        assert (await limiter.take([narrow, wide])).allowed
    refused = await limiter.take([narrow, wide])

    assert (refused.allowed, refused.refused) == (False, 1)
    assert refused.states[0].remaining == 3


async def test_redis_refills_from_its_own_clock(redis: Redis, prefix: str) -> None:
    limiter = RedisRateLimiter(redis)
    bucket = Bucket(f"{prefix}:fast", Rate(per_second=20, burst=1))  # 50 ms per token

    assert (await limiter.take([bucket])).allowed
    refused = await limiter.take([bucket])
    assert not refused.allowed
    await asyncio.sleep(refused.retry_after_ms / 1000 + 0.005)
    assert (await limiter.take([bucket])).allowed


async def test_redis_concurrent_takes_never_exceed_the_bucket(redis: Redis, prefix: str) -> None:
    """Two clients, as two replicas would be: the script is the only thing keeping the count."""
    other = Redis.from_url(os.environ[TEST_REDIS_ENV], decode_responses=True)
    try:
        limiters = [RedisRateLimiter(redis), RedisRateLimiter(other)]
        bucket = Bucket(f"{prefix}:race", Rate.per_minute(1, 10))

        decisions = await asyncio.gather(*(limiters[i % 2].take([bucket]) for i in range(200)))
    finally:
        await other.aclose()

    assert sum(d.allowed for d in decisions) == 10
