"""One address's verification answer: the cache first, then the verifier."""

import asyncio

from prospektor.pipeline.models import Checked
from prospektor.pipeline.ports import VerificationCache
from prospektor.verify.provider import Verifier
from prospektor.verify.run import _RETRY_DELAY, CONCURRENT_LOOKUPS, ask_verdict


class EmailChecker:
    """Make one per search (local mode) or per task (a worker).

    An address is asked about once however many leads share it, and nothing is asked after the
    verifier refuses the account.
    """

    def __init__(self, verifier: Verifier, cache: VerificationCache, retry_delay: float = _RETRY_DELAY):
        self.rejected: list[str] = []
        self.verifier = verifier
        self._cache = cache
        self._retry_delay = retry_delay
        self._limit = asyncio.Semaphore(CONCURRENT_LOOKUPS)
        self._answers: dict[str, asyncio.Future[Checked]] = {}

    async def check(self, address: str) -> Checked:
        if address not in self._answers:
            self._answers[address] = asyncio.ensure_future(self._check(address))
        return await self._answers[address]

    async def _check(self, address: str) -> Checked:
        if cached := await self._cache.get(address):
            return Checked(status=cached, origin="cache")
        async with self._limit:
            verdict = await ask_verdict(address, self.verifier, self.rejected, self._retry_delay)
        if verdict is None:
            return Checked(status="unknown", origin="failed")
        # "unknown" may resolve later, so it is asked again on the next run.
        if verdict.status != "unknown":
            await self._cache.put(address, verdict.verifier, verdict.status)
        return Checked(status=verdict.status, origin="verifier", verifier=verdict.verifier)
