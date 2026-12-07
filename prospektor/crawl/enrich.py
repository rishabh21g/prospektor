import asyncio
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable

import dns.asyncresolver
import dns.exception
import dns.resolver

from prospektor.core.emails import FREEMAIL_DOMAINS, email_domain
from prospektor.core.merge import merge_site
from prospektor.core.models import Lead, SiteResult
from prospektor.core.store import CrawlCache
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots
from prospektor.crawl.site import crawl_site

CONCURRENT_DOMAINS = 20
_PROGRESS_EVERY = 100


async def has_mx(domain: str) -> bool | None:
    """Whether the domain publishes a mail server. None when DNS did not answer in time."""
    if domain in FREEMAIL_DOMAINS:
        return True
    try:
        await dns.asyncresolver.resolve(domain, "MX", lifetime=5)
        return True
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
        return False
    except dns.exception.DNSException:
        return None


async def _crawl_sites(
    urls: list[str],
    domain_of_url: dict[str, str],
    cache: CrawlCache,
    fetcher: Fetcher,
    delay: float,
    on_status: Callable[[str], None],
    need_text: bool = False,
) -> dict[str, SiteResult]:
    # Without a working browser there is nothing new to try on a cached block.
    browser = bool(urls) and await fetcher.browser_ready()
    if fetcher.wants_browser and urls and not browser:
        on_status("Browser tier unavailable (needs the 'browser' extra and `playwright install chromium`).")
    results = {
        url: cached for url in urls if (cached := cache.get(url, need_text=need_text, retry_blocked=browser))
    }
    pending = defaultdict(list)
    for url in urls:
        if url not in results:
            pending[domain_of_url[url]].append(url)
    todo = sum(len(group) for group in pending.values())
    if not todo:
        return results
    on_status(f"Crawling {todo} websites ({len(results)} already cached)...")

    robots = Robots(fetcher)
    limit = asyncio.Semaphore(CONCURRENT_DOMAINS)
    done = 0

    async def crawl_domain(group: list[str]) -> None:
        nonlocal done
        # One domain at a time per worker, so a site never sees parallel requests.
        async with limit:
            for url in group:
                try:
                    result = await crawl_site(url, fetcher, robots, delay)
                except Exception:
                    # One malformed URL or odd response must never fail the whole run.
                    result = SiteResult(url=url, status="error")
                results[url] = result
                # Network errors are often transient, so they are retried on the next run.
                if result.status != "error":
                    cache.put(result, browser=browser)
                done += 1
                if done % _PROGRESS_EVERY == 0:
                    on_status(f"  crawled {done}/{todo}")
                await asyncio.sleep(delay)

    await asyncio.gather(*(crawl_domain(group) for group in pending.values()))
    return results


async def _check_mx(leads: list[Lead], check: Callable[[str], Awaitable[bool | None]]) -> list[Lead]:
    domains = {email_domain(email.value) for lead in leads for email in lead.emails}
    limit = asyncio.Semaphore(50)

    async def one(domain: str) -> tuple[str, bool | None]:
        async with limit:
            return domain, await check(domain)

    mx = dict(await asyncio.gather(*(one(domain) for domain in domains)))
    return [
        lead.model_copy(
            update={"emails": [e.model_copy(update={"mx": mx[email_domain(e.value)]}) for e in lead.emails]}
        )
        for lead in leads
    ]


async def enrich_leads(
    leads: list[Lead],
    cache: CrawlCache,
    fetcher: Fetcher | None = None,
    check_mx: Callable[[str], Awaitable[bool | None]] = has_mx,
    delay: float = 1.0,
    on_status: Callable[[str], None] = lambda message: None,
    need_text: bool = False,
    browser: bool = False,
) -> tuple[list[Lead], dict[str, int]]:
    """Crawl each lead's own website, merge what it publishes, and MX-check every email.

    Leads whose only site is a shared host (a Facebook page) are not crawled.
    need_text re-crawls sites whose cached result predates text capture (for ICP scoring).
    browser loads blocked and JavaScript-only pages in a headless browser, and re-crawls
    sites cached as blocked; it is ignored when a fetcher is passed in.
    """
    owns_fetcher = fetcher is None
    fetcher = fetcher or Fetcher(browser=browser)
    try:
        domain_of_url = {lead.website: lead.domain for lead in leads if lead.website and lead.domain}
        sites = await _crawl_sites(list(domain_of_url), domain_of_url, cache, fetcher, delay, on_status, need_text)
    finally:
        if owns_fetcher:
            await fetcher.aclose()

    merged = [merge_site(lead, sites[lead.website]) if lead.website in sites else lead for lead in leads]
    on_status("Checking email domains...")
    merged = await _check_mx(merged, check_mx)
    return merged, dict(Counter(site.status for site in sites.values()))
