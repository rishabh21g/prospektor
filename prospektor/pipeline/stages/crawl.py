"""crawl: one site into the site cache. It never touches a lead."""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel

from prospektor.core.models import Lead, SiteResult
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots
from prospektor.crawl.site import crawl_site
from prospektor.pipeline.ports import SiteCache


class CrawlOutcome(BaseModel):
    site: SiteResult
    cached: bool


def crawlable(lead: Lead) -> bool:
    """A lead whose only site is a shared host (a Facebook page) is not crawled."""
    return bool(lead.website and lead.domain)


async def crawl(
    url: str,
    *,
    cache: SiteCache,
    fetcher: Fetcher,
    robots: Robots,
    need_text: bool = False,
    browser: bool = False,
    delay: float = 1.0,
    site_crawler: Callable[..., Awaitable[SiteResult]] = crawl_site,
) -> CrawlOutcome:
    """need_text re-crawls a site cached before text capture. browser says the browser tier is
    ready, which gives a site cached as blocked one more try."""
    if cached := await cache.get(url, need_text=need_text, retry_blocked=browser):
        return CrawlOutcome(site=cached, cached=True)
    try:
        result = await site_crawler(url, fetcher, robots, delay)
    except Exception:
        # One malformed URL or odd response must never fail the whole run.
        result = SiteResult(url=url, status="error")
    # Network errors are often transient, so they are not cached and the next run tries again.
    if result.status != "error":
        await cache.put(result, browser=browser)
    return CrawlOutcome(site=result, cached=False)
