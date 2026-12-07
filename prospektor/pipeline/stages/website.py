"""website: find the site of a lead the place sources describe without one (website search).

The stage neither stores nor crawls: it answers with a site or with why there is none. The search
provider's answer is cached before anything else happens, so a repeat never pays for it again.
"""

import hashlib
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel

from prospektor.core.models import Lead, borrowed
from prospektor.core.normalize import domain_of
from prospektor.resolution.keys import is_generic, name_key
from prospektor.sources.spec import ORG_SCOPED_SOURCES
from prospektor.websearch.candidates import business_sites
from prospektor.websearch.match import Decision, accept_pick, decide, words
from prospektor.websearch.provider import Candidate, Query


class Lookup(BaseModel):
    """What the cache keeps for one business: the provider's filtered answer, and the model's decision."""

    provider: str
    fetched: str  # ISO date the provider was asked
    candidates: list[Candidate] = []
    picked: Decision | None = None


class LookupCache(Protocol):
    async def get(self, key: str) -> Lookup | None: ...

    async def put(self, key: str, lookup: Lookup) -> None: ...


class WebsiteOutcome(BaseModel):
    """The task's result row. `searched` is true only when a provider was asked, and paid, in this run."""

    website: str | None = None
    domain: str | None = None
    source: str | None = None  # the search provider
    method: str | None = None
    confidence: float = 0.0
    reason: str | None = None  # why there is no website
    searched: bool = False
    asked_model: bool = False


# The provider chain: the provider that answered and its results, or None when none may be asked.
SearchWeb = Callable[[Query], Awaitable[tuple[str, list[Candidate]] | None]]
# The model's (choice, confidence) among the candidates, or None when it cannot be asked.
Pick = Callable[[Lead, tuple[Candidate, ...]], Awaitable[tuple[int, float] | None]]


def query_for(lead: Lead) -> Query | None:
    """Name and locality; the phone is never sent. None for a lead that cannot be told from others."""
    place = lead.locality or lead.postcode
    if not lead.name.strip() or not place or is_generic(name_key(lead.name)):
        return None
    return Query(text=f"{lead.name.strip()} {place.strip()}", country=lead.country)


def cache_key(lead: Lead) -> str:
    identity = "|".join([" ".join(words(lead.name)), " ".join(words(lead.locality or lead.postcode)), (lead.country or "").lower()])
    return hashlib.sha256(identity.encode()).hexdigest()[:32]


def org_scoped(lead: Lead) -> bool:
    """Its name came through the organisation's own key, so it goes to no platform provider."""
    return lead.source in ORG_SCOPED_SOURCES or borrowed(lead)


def _why_not(lead: Lead) -> str | None:
    if lead.website:
        return "has_website"
    if org_scoped(lead):
        return "org_scoped"
    return None if query_for(lead) else "not_searchable"


async def find_website(lead: Lead, *, search: SearchWeb, cache: LookupCache, pick: Pick | None = None) -> WebsiteOutcome:
    if reason := _why_not(lead):
        return WebsiteOutcome(reason=reason)
    key, searched = cache_key(lead), False
    known = await cache.get(key)
    if known is None:
        answered = await search(query_for(lead))
        if answered is None:
            return WebsiteOutcome(reason="search_unavailable")
        provider, results = answered
        known = Lookup(provider=provider, fetched=datetime.now(UTC).date().isoformat(), candidates=business_sites(results))
        # Now, not with the task's commit: a task that dies after this line does not pay again.
        await cache.put(key, known)
        searched = True

    decision, asked_model = known.picked or decide(lead, known.candidates), False
    if decision.ask:
        picked = await pick(lead, decision.ask) if pick else None
        if picked is None:
            decision = Decision(reason="model_unavailable")
        else:
            decision, asked_model = accept_pick(decision.ask, *picked), True
            await cache.put(key, known.model_copy(update={"picked": decision}))
    return WebsiteOutcome(
        website=decision.url,
        domain=domain_of(decision.url),
        source=known.provider if decision.url else None,
        method=decision.method,
        confidence=decision.confidence,
        reason=decision.reason,
        searched=searched,
        asked_model=asked_model,
    )
