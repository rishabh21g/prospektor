"""The provider gate and the circuit flag of `worker-enrich`. No Redis: the in-memory twins."""

import asyncio

import pytest

from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.storage.redis import MemoryCoordination
from prospektor.tasks.limits import Busy, Circuit, ProviderGate, circuit_key


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


def gate_for(clock, **options) -> ProviderGate:
    limiter = MemoryRateLimiter(clock)
    return ProviderGate("fake", limiter, **dict(per_second=2, concurrency=5, sleep=clock.sleep) | options)


async def call(gate: ProviderGate, clock: Clock) -> float:
    async with gate.slot():
        return clock.now


def test_calls_beyond_the_rate_wait_for_their_token():
    clock = Clock()
    gate = gate_for(clock)

    async def run():
        return [await call(gate, clock) for _ in range(4)]

    started = asyncio.run(run())
    # Two tokens at once, then one every half second.
    assert started[:2] == [1000.0, 1000.0] and started[2] == pytest.approx(1000.5) and started[3] == pytest.approx(1001.0)


def test_a_wait_longer_than_the_task_can_afford_puts_the_call_off():
    clock = Clock()
    gate = gate_for(clock, per_second=0.01, max_wait_s=30)

    async def run():
        await call(gate, clock)
        with pytest.raises(Busy) as refused:
            await call(gate, clock)
        return refused.value

    assert asyncio.run(run()).delay.total_seconds() > 0 and clock.now == 1000.0


def test_a_bucket_that_cannot_be_read_fails_closed():
    class Down:
        async def take(self, buckets, cost=1):
            raise ConnectionError("redis is down")

    gate = ProviderGate("fake", Down(), per_second=5, concurrency=5)
    called = []

    async def run():
        with pytest.raises(Busy):
            async with gate.slot():
                called.append(1)

    asyncio.run(run())
    assert called == []


def test_no_more_calls_are_in_flight_than_the_process_allows():
    gate = ProviderGate("fake", MemoryRateLimiter(), per_second=1000, concurrency=2)
    in_flight = peak = 0

    async def one():
        nonlocal in_flight, peak
        async with gate.slot():
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.01)
            in_flight -= 1

    async def run():
        await asyncio.gather(*(one() for _ in range(6)))

    asyncio.run(run())
    assert peak == 2


def test_a_circuit_stays_open_for_its_minute_and_then_closes():
    now = [50.0]
    keys = MemoryCoordination(lambda: now[0])
    breaker = Circuit(keys)

    async def run():
        assert await breaker.reason("fake") is None
        await breaker.open("fake", "insufficient credits")
        open_for = await breaker.reason("fake"), await breaker.reason("other")
        now[0] += 61
        return open_for, await breaker.reason("fake")

    assert asyncio.run(run()) == (("insufficient credits", None), None)
    assert circuit_key("fake") == "pk:cb:fake"


def test_a_circuit_that_cannot_be_read_reads_as_closed():
    class Down:
        async def get(self, key):
            raise ConnectionError

        async def put(self, key, value, ttl_ms):
            raise ConnectionError

    async def run():
        breaker = Circuit(Down())
        await breaker.open("fake", "refused")
        return await breaker.reason("fake")

    assert asyncio.run(run()) is None
