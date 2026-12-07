"""Politeness shared by every crawl worker: the per-domain gate and the in-flight URL lock.

Both are keys with an expiry in Redis. When Redis cannot be reached the gate falls
back to a delay inside this process and the lock is skipped.
"""

import asyncio
import hashlib
import logging
import random
import time
from typing import Protocol
from urllib.parse import urlsplit

from prospektor.core.normalize import domain_of

logger = logging.getLogger(__name__)

GATE_DELAY_MS = 1000
GATE_MAX_WAIT_S = 15.0
GATE_JITTER_S = 0.1
URL_LOCK_TTL_MS = 120_000


class Keys(Protocol):
    """Owner-checked keys with expiry: `storage.redis.Coordination` is one."""

    async def acquire(self, key: str, owner: str, ttl_ms: int) -> bool: ...

    async def release(self, key: str, owner: str) -> bool: ...


class GateStarved(Exception):
    """A task waited too long for its domain: many URLs of one domain are in flight."""


def gate_domain(url: str) -> str:
    """The registered domain; the full host for a shared host."""
    return domain_of(url) or (urlsplit(url).hostname or url).lower()


def gate_key(domain: str) -> str:
    return f"pk:crawl:gate:{domain}"


def url_lock_key(url_key: str) -> str:
    return f"pk:crawl:url:{hashlib.sha1(url_key.encode()).hexdigest()}"


class DomainGate:
    """At most one request per `delay_ms` to a domain, whichever worker sends it."""

    def __init__(self, keys: Keys, delay_ms: int = GATE_DELAY_MS, max_wait_s: float = GATE_MAX_WAIT_S):
        self._keys = keys
        self.delay_ms = delay_ms
        self.max_wait_s = max_wait_s
        self._local: dict[str, float] = {}  # used only while Redis is unreachable

    async def take(self, domain: str) -> bool:
        """Claim the next request slot of the domain. False when one was taken inside the delay."""
        try:
            return await self._keys.acquire(gate_key(domain), "1", self.delay_ms)
        except Exception:
            logger.warning("domain gate unavailable; politeness holds in this process only", exc_info=True)
            return self._take_local(domain)

    def _take_local(self, domain: str) -> bool:
        now = time.monotonic()
        if self._local.get(domain, 0.0) > now:
            return False
        self._local = {name: until for name, until in self._local.items() if until > now}
        self._local[domain] = now + self.delay_ms / 1000
        return True

    def for_task(self) -> "TaskGate":
        return TaskGate(self)


class TaskGate:
    """One crawl task's passes through the gate, with the total it has waited."""

    def __init__(self, gate: DomainGate):
        self._gate = gate
        self.waited_s = 0.0
        self.starved = False

    async def wait(self, url: str) -> None:
        """Return when this task may send a request to the URL's domain. Raises GateStarved."""
        domain = gate_domain(url)
        while not await self._gate.take(domain):
            pause = self._gate.delay_ms / 4000 + random.uniform(0, GATE_JITTER_S)
            if self.waited_s + pause > self._gate.max_wait_s:
                self.starved = True
                raise GateStarved(domain)
            await asyncio.sleep(pause)
            self.waited_s += pause


class UrlLock:
    """One crawl of a site at a time across workers; released only by the task that took it."""

    def __init__(self, keys: Keys, ttl_ms: int = URL_LOCK_TTL_MS):
        self._keys = keys
        self._ttl_ms = ttl_ms

    async def acquire(self, url_key: str, owner: str) -> bool:
        try:
            return await self._keys.acquire(url_lock_key(url_key), owner, self._ttl_ms)
        except Exception:
            logger.warning("URL lock unavailable; crawling without it", exc_info=True)
            return True

    async def release(self, url_key: str, owner: str) -> None:
        try:
            await self._keys.release(url_lock_key(url_key), owner)
        except Exception:
            logger.warning("URL lock could not be released; it expires by itself", exc_info=True)
