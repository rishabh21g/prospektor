"""One domain's found addresses: the shared cache first, then the finder.

This is the seam a connector with the `find_email` capability plugs into: `sources/live/` holds
icypeas, hunter, anymailfinder, findymail and prospeo. A finder whose answers name people
(`personal = True`) is asked only for a search that keeps personal addresses, and its answers never
enter the shared cache.
"""

import asyncio
import logging
from datetime import date
from typing import Protocol

from prospektor.core.emails import clean_email, email_domain
from prospektor.core.normalize import domain_of
from prospektor.pipeline.ports import Finds
from prospektor.sources.base import CallContext
from prospektor.sources.record import ContactValue

logger = logging.getLogger(__name__)

# The acceptance rule: a provider's address is taken only at this confidence or above.
MIN_CONFIDENCE = 0.7


def confident(confidence: float | None) -> bool:
    """Whether a provider is sure enough of an address. One it gave no confidence for is not."""
    return confidence is not None and confidence >= MIN_CONFIDENCE


class EmailFinder(Protocol):
    """The `find_email` interface: addresses the provider knows for a domain.

    It returns known addresses only, never ones built from a pattern. One that looks up named people
    says so with `personal = True`.
    """

    name: str

    async def find(self, domain: str, ctx: CallContext) -> list[ContactValue]: ...


class FinderCache(Protocol):
    """`email_finder_cache`: platform-key results by domain. A domain with no address is cached too."""

    async def get(self, domain: str, provider: str) -> Finds | None: ...

    async def put(self, domain: str, provider: str, finds: Finds) -> None: ...


def is_personal(finder: object) -> bool:
    """Whether a finder's addresses are named people's: asked only when the search keeps those."""
    return bool(getattr(finder, "personal", False))


def owned(emails: list[str], domain: str) -> list[str]:
    """The plausible addresses at the lead's own domain. One at a public mail host is not trusted
    from a finder, unlike one the business published itself."""
    cleaned = dict.fromkeys(email for email in map(clean_email, emails) if email)
    return [email for email in cleaned if domain_of(email_domain(email)) == domain]


class DomainFinder:
    """Make one per task. A domain is asked about once however many leads of the task share it."""

    guessed = False  # its addresses are ones the provider knows

    def __init__(self, finder: EmailFinder, cache: FinderCache, ctx: CallContext, *, today=date.today):
        self.name = finder.name
        self.personal = is_personal(finder)
        self._finder = finder
        self._cache = cache
        self._ctx = ctx
        self._today = today
        self._answers: dict[str, asyncio.Future[Finds | None]] = {}

    async def find(self, domain: str) -> Finds | None:
        if domain not in self._answers:
            self._answers[domain] = asyncio.ensure_future(self._find(domain))
        return await self._answers[domain]

    async def _find(self, domain: str) -> Finds | None:
        if not self.personal and (cached := await self._cache.get(domain, self.name)):
            return cached
        try:
            values = await self._finder.find(domain, self._ctx)
        except Exception as error:
            # The reason only: a provider's error text can carry the request, key included.
            logger.warning("the finder gave no answer for a domain (%s)", type(error).__name__)
            return None
        finds = Finds(emails=owned([value.value for value in values], domain), checked=self._today())
        if not self.personal:
            await self._cache.put(domain, self.name, finds)
        return finds
