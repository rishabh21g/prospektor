"""The in-process runner behind find_leads(): the stages the workers run, called in order.

Leads live in memory and the caches are v1's files under $PROSPEKTOR_HOME; there are no orgs,
credits or queue.
"""

import asyncio
import functools
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from prospektor.ai.client import DEFAULT_CONCURRENCY, make_client
from prospektor.ai.icp import score_leads
from prospektor.ai.outreach import suggest_outreach
from prospektor.core.models import Lead, SearchResult, SiteResult
from prospektor.core.suppression import Suppression
from prospektor.crawl.enrich import CONCURRENT_DOMAINS, has_mx
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots
from prospektor.crawl.site import crawl_site
from prospektor.pipeline import local_ports
from prospektor.pipeline.events import (
    BROWSER_UNAVAILABLE,
    VERIFIER,
    Event,
    RulesApplied,
    SearchWarning,
    SourceSkipped,
    StageCompleted,
    StageProgress,
    StageStarted,
)
from prospektor.pipeline.local_finding import local_chain
from prospektor.pipeline.models import MergeOutcome, Search, Tally
from prospektor.pipeline.ports import AiSteps, Ports, VerificationCache
from prospektor.pipeline.stages.crawl import crawl, crawlable
from prospektor.pipeline.stages.enrich import enrich
from prospektor.pipeline.stages.finalize import finalize
from prospektor.pipeline.stages.merge import merge
from prospektor.pipeline.stages.opener import opener
from prospektor.pipeline.stages.plan import plan
from prospektor.pipeline.stages.resolve import resolve
from prospektor.pipeline.stages.score import score
from prospektor.pipeline.verification import EmailChecker
from prospektor.sources.finders import build_finders
from prospektor.verify.cache import FILE_NAME as VERIFY_CACHE
from prospektor.verify.chain import VerifierChain, build_verifier, make_verifier
from prospektor.verify.provider import Verifier

CRAWL_DELAY = 1.0
AI_OFF = "ai_off"
AI_OFF_DETAIL = (
    "No AI provider is configured (PROSPEKTOR_ANTHROPIC_API_KEY, PROSPEKTOR_OPENAI_API_KEY or "
    "PROSPEKTOR_AI_BASE_URL): leads get a rule-based score and no openers."
)
_PROGRESS_EVERY = 100
_ENRICH_CONCURRENCY = 50
_MX_CONCURRENCY = 50  # DNS questions in flight
_STORE_CONCURRENCY = 50  # merges and cache reads in flight


@dataclass(frozen=True)
class Parts:
    """What local mode plugs into the stages. find_leads passes its own module's names."""

    make_client: Callable[[], Any] = make_client
    make_verifier: Callable[[], Verifier] = make_verifier
    # The finder chain from the user's own keys (None without one), and the verifier its finds are
    # checked with when the search did not ask for verification itself.
    make_finders: Callable[[], tuple[Any, ...] | None] = functools.partial(build_finders, platform=False)
    find_verifier: Callable[[], Verifier | None] = build_verifier
    make_http: Callable[[], httpx.AsyncClient] = lambda: httpx.AsyncClient()
    score_leads: Callable[..., Awaitable[tuple[list[Lead], Any]]] = score_leads
    suggest_outreach: Callable[..., Awaitable[tuple[list[Lead], Any]]] = suggest_outreach
    place_postcodes: Callable[[Path], dict[str, set[str]]] = local_ports.place_postcodes
    make_fetcher: Callable[..., Fetcher] = Fetcher
    crawl_site: Callable[..., Awaitable[SiteResult]] = crawl_site
    check_mx: Callable[[str], Awaitable[bool | None]] = has_mx
    crawl_delay: float = CRAWL_DELAY


def _once(
    check: Callable[[str], Awaitable[bool | None]], concurrency: int = _MX_CONCURRENCY
) -> Callable[[str], Awaitable[bool | None]]:
    """Ask about each domain once, however many leads share it, and a bounded number at a time."""
    answers: dict[str, asyncio.Future] = {}
    limit = asyncio.Semaphore(concurrency)

    async def ask(domain: str) -> bool | None:
        async with limit:
            return await check(domain)

    async def asked(domain: str) -> bool | None:
        if domain not in answers:
            answers[domain] = asyncio.ensure_future(ask(domain))
        return await answers[domain]

    return asked


async def _each(items: list, work: Callable[[Any], Awaitable[Any]], concurrency: int) -> list:
    """work over every item, a bounded number at a time; the results in the order of the items."""
    limit = asyncio.Semaphore(concurrency)

    async def one(item):
        async with limit:
            return await work(item)

    tasks = [asyncio.ensure_future(one(item)) for item in items]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        # Nothing keeps running after a failure: the caller is about to close what the rest use.
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def _crawl_all(search: Search, leads: list[Lead], ports: Ports, fetcher: Fetcher, parts: Parts) -> dict[str, str]:
    """Crawl every site not already cached; the status of each site by URL, in lead order."""
    domain_of_url = {lead.website: lead.domain for lead in leads if crawlable(lead)}
    urls = list(domain_of_url)
    # Without a working browser there is nothing new to try on a cached block.
    browser = bool(urls) and await fetcher.browser_ready()
    if fetcher.wants_browser and urls and not browser:
        await ports.events.emit(search.id, SearchWarning(code=BROWSER_UNAVAILABLE))
    need_text = bool(search.icp)

    cached = await _each(
        urls, lambda url: ports.sites.get(url, need_text=need_text, retry_blocked=browser), _STORE_CONCURRENCY
    )
    statuses = {url: site.status for url, site in zip(urls, cached) if site}
    pending = defaultdict(list)
    for url in urls:
        if url not in statuses:
            pending[domain_of_url[url]].append(url)
    todo = sum(len(group) for group in pending.values())
    if not todo:
        return statuses
    await ports.events.emit(search.id, StageStarted(stage="crawl", total=todo, cached=len(statuses)))

    robots = Robots(fetcher)
    done = failed = 0

    async def crawl_domain(group: list[str]) -> None:
        nonlocal done, failed
        # One URL at a time inside a domain, so a site never sees parallel requests.
        for url in group:
            outcome = await crawl(
                url,
                cache=ports.sites,
                fetcher=fetcher,
                robots=robots,
                need_text=need_text,
                browser=browser,
                delay=parts.crawl_delay,
                site_crawler=parts.crawl_site,
            )
            statuses[url] = outcome.site.status
            done += 1
            failed += outcome.site.status == "error"
            if done % _PROGRESS_EVERY == 0:
                await ports.events.emit(search.id, StageProgress(stage="crawl", done=done, total=todo, failed=failed))
            await asyncio.sleep(parts.crawl_delay)

    await _each(list(pending.values()), crawl_domain, CONCURRENT_DOMAINS)
    # Crawls finish in any order; the statuses are reported in the order of the leads.
    return {url: statuses[url] for url in urls}


async def _crawl_and_merge(search: Search, ports: Ports, tally: Tally, parts: Parts) -> None:
    leads = [lead for lead in await ports.leads.list(search.id) if crawlable(lead)]
    fetcher = parts.make_fetcher(browser=search.browser)
    try:
        statuses = await _crawl_all(search, leads, ports, fetcher, parts)
    finally:
        await fetcher.aclose()
    tally.crawled(statuses)

    def merge_lead(lead: Lead) -> Awaitable[MergeOutcome]:
        return merge(search, lead.id, ports, crawl_failed=statuses[lead.website] == "error")

    for outcome in await _each(leads, merge_lead, _STORE_CONCURRENCY):
        tally.merged(outcome)


async def _announce_verification(search: Search, leads: list[Lead], cache: VerificationCache, ports: Ports) -> None:
    addresses = dict.fromkeys(email.value for lead in leads for email in lead.emails)
    cached = sum(1 for status in await _each(list(addresses), cache.get, _STORE_CONCURRENCY) if status)
    if todo := len(addresses) - cached:
        await ports.events.emit(search.id, StageStarted(stage="verify", total=todo, cached=cached))


async def _enrich_all(search: Search, ports: Ports, tally: Tally, cache: VerificationCache) -> None:
    leads = await ports.leads.list(search.id)
    if search.crawl:
        await ports.events.emit(search.id, StageStarted(stage="enrich"))
    if ports.emails and search.verifies:
        await _announce_verification(search, leads, cache, ports)
    # A lead with no address yet goes through too when a finder may find it one.
    with_emails = [lead.id for lead in leads if lead.emails or (ports.finder and lead.domain)]
    for outcome in await _each(with_emails, lambda lead_id: enrich(search, lead_id, ports), _ENRICH_CONCURRENCY):
        tally.enriched(outcome)
    if not ports.emails:
        return
    for source, reason in _verifier_refusals(ports).items():
        await ports.events.emit(search.id, SourceSkipped(source=source, reason=reason))
    counts = {
        "looked_up": tally.verified("verifier"),
        "cached": tally.verified("cache"),
        "failed": tally.verified("failed"),
    }
    await ports.events.emit(search.id, StageCompleted(stage="verify", counts=counts))


def _verifier_refusals(ports: Ports) -> dict[str, str]:
    """Each verifier that refused its key: every link of a chain that did, or the lone verifier."""
    verifier = ports.emails.verifier if ports.emails else None
    if isinstance(verifier, VerifierChain):
        return dict(verifier.refused)
    return {VERIFIER: ports.emails.rejected[0]} if ports.emails and ports.emails.rejected else {}


async def _score_all(search: Search, ports: Ports, tally: Tally) -> None:
    if ports.ai is not None and ports.ai.client is None:
        await ports.events.emit(search.id, SearchWarning(code=AI_OFF, detail=AI_OFF_DETAIL))
    await ports.events.emit(search.id, StageStarted(stage="score"))
    lead_ids = [lead.id for lead in await ports.leads.list(search.id)]
    for outcome in await _each(lead_ids, lambda lead_id: score(search, lead_id, ports), DEFAULT_CONCURRENCY):
        tally.scored_lead(outcome)
    for outcome in await _each(lead_ids, lambda lead_id: opener(search, lead_id, ports), DEFAULT_CONCURRENCY):
        tally.drafted(outcome)


async def _run(search: Search, ports: Ports, parts: Parts, verifications: VerificationCache) -> SearchResult:
    tally = Tally()
    the_plan = await plan(search, ports)
    tally.resolved(await resolve(search, the_plan, ports))
    if search.crawl:
        await _crawl_and_merge(search, ports, tally, parts)
    if search.crawl or ports.emails:
        await _enrich_all(search, ports, tally, verifications)
    if ports.ai:
        await _score_all(search, ports, tally)
    if tally.removed:
        removed = tally.removed
        await ports.events.emit(
            search.id,
            RulesApplied(
                suppressed_leads=removed.leads,
                suppressed_emails=removed.suppressed_emails,
                personal_emails=removed.personal_emails,
            ),
        )
    return await finalize(search, the_plan, tally, ports)


async def _run_and_close(
    search: Search,
    home: Path,
    events: local_ports.StatusEvents,
    parts: Parts,
    ai: AiSteps | None,
    verifier: Verifier | None,
    finders: tuple[Any, ...] | None = None,
) -> SearchResult:
    sites = local_ports.FileSiteCache(home / "crawl.sqlite")
    verifications = local_ports.FileVerificationCache(home / VERIFY_CACHE)
    http = parts.make_http() if finders else None

    def refused(name: str, reason: str) -> None:
        asyncio.ensure_future(events.emit(search.id, SourceSkipped(source=name, reason=reason)))

    ports = Ports(
        leads=local_ports.MemoryLeads(),
        sites=sites,
        geocodes=local_ports.FileGeocodeCache(home),
        places=local_ports.OvertureExtract(home, parts.place_postcodes),
        suppression=Suppression(home),
        scratch=local_ports.MemoryScratch(),
        events=events,
        check_mx=_once(parts.check_mx),
        emails=EmailChecker(verifier, verifications) if verifier else None,
        ai=ai,
        finder=local_chain(finders, search.id, http, refused) if finders and http else None,
    )
    try:
        return await _run(search, ports, parts, verifications)
    finally:
        sites.close()
        verifications.close()
        if verifier:
            await verifier.aclose()
        if http:
            await http.aclose()


def run_local(
    search: Search,
    home: Path,
    on_status: Callable[[str], None] = lambda message: None,
    on_event: Callable[[Event], None] | None = None,
    parts: Parts = Parts(),
) -> SearchResult:
    """Run one search to the end in this process. Blocks; starts its own event loop."""
    ai = None
    if search.icp:
        if not search.crawl:
            raise ValueError("Scoring needs the website text, so it cannot be combined with --no-crawl")
        # No configured model is not an error: scoring falls back to the heuristic and openers are skipped.
        ai = AiSteps(client=parts.make_client(), score=parts.score_leads, outreach=parts.suggest_outreach)
    # Likewise before the download and the crawl.
    verifier = parts.make_verifier() if search.verifies else None
    finders = parts.make_finders() if search.find_emails and search.crawl else None
    if finders and verifier is None:
        # A found address is attached only once a verifier has answered for it.
        verifier = parts.find_verifier()
        if verifier is None:
            on_status("Email finders are configured but no verifier key is set, so finding is skipped")
            finders = None
    if finders:
        on_status("Email finders, in the order they are asked: " + ", ".join(finder.name for finder in finders))
    events = local_ports.StatusEvents(on_status, on_event)
    return asyncio.run(_run_and_close(search, home, events, parts, ai, verifier, finders))
