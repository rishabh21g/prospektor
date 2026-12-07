"""The finder chain in local mode (the CLI and the MCP server): the user's own keys, no credits, no queue.

Each provider is paced to the rate its declaration gives, and one that refuses its key is not asked
again in this run. Answers are remembered for the run only.
"""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from prospektor.pipeline.finding import DomainFinder, is_personal
from prospektor.pipeline.ports import Finds
from prospektor.sources.base import CallContext
from prospektor.sources.budget import Budget
from prospektor.sources.errors import SourceRejected

LOCAL_ORG = "local"
# A local run has no task lease; a find is bounded by the connector's own timeout instead.
_NO_DEADLINE = timedelta(days=1)


class MemoryFinderCache:
    """A domain's answer per provider, for one run."""

    def __init__(self) -> None:
        self._held: dict[tuple[str, str], Finds] = {}

    async def get(self, domain: str, provider: str) -> Finds | None:
        return self._held.get((domain, provider))

    async def put(self, domain: str, provider: str, finds: Finds) -> None:
        self._held[(domain, provider)] = finds


class Paced:
    """One finder at most at its declared rate and concurrency. A refused key turns it off for the run."""

    def __init__(self, finder: Any, on_refused: Callable[[str, str], None], clock=time.monotonic):
        self.name = finder.name
        self.personal = is_personal(finder)
        self.refused: str | None = None
        self._finder = finder
        self._on_refused = on_refused
        self._clock = clock
        limit = getattr(getattr(finder, "spec", None), "rate_limit", None)
        self._interval = 1 / limit.requests_per_second if limit else 0.0
        self._slots = asyncio.Semaphore(limit.concurrency if limit else 1)
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def _wait_turn(self) -> None:
        async with self._lock:
            wait = self._next - self._clock()
            if wait > 0:
                await asyncio.sleep(wait)
            self._next = max(self._clock(), self._next) + self._interval

    async def find(self, domain: str, ctx: CallContext) -> list:
        if self.refused:
            raise SourceRejected(self.refused)
        async with self._slots:
            await self._wait_turn()
            try:
                return await self._finder.find(domain, ctx)
            except SourceRejected as refused:
                if self.refused is None:
                    self.refused = str(refused)
                    self._on_refused(self.name, self.refused)
                raise


def local_chain(
    finders: tuple[Any, ...], search_id: str, http: httpx.AsyncClient, on_refused: Callable[[str, str], None]
) -> tuple[Any, ...]:
    """The chain the enrich stage asks: each provider paced and asked once per domain."""
    cache = MemoryFinderCache()
    deadline = datetime.now(UTC) + _NO_DEADLINE

    def link(finder: Any) -> Any:
        if getattr(finder, "guessed", False):
            return finder
        ctx = CallContext(org_id=LOCAL_ORG, search_id=search_id, budget=Budget(finder.name), deadline=deadline, http=http)
        return DomainFinder(Paced(finder, on_refused), cache, ctx)

    return tuple(link(finder) for finder in finders)
