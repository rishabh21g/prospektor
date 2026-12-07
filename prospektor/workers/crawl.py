"""`worker-crawl`: one site into `site_cache`, on the `crawl` queue. It never touches a lead.

`prospektor-worker --queues crawl --module prospektor.workers.crawl`
"""

import asyncio
import json
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from prospektor import tasks
from prospektor.core.models import SiteResult
from prospektor.crawl.robots import Robots
from prospektor.pipeline.stages.crawl import CrawlOutcome, crawl
from prospektor.storage.caches import PgSiteCache, url_key
from prospektor.tasks import SiteCrawlMessage, TaskMessage
from prospektor.workers import graph
from prospektor.workers.runtime import Runtime, get_runtime
from prospektor.workers.stage import Defer, Done, TaskContext, run_stage

logger = logging.getLogger(__name__)

# What the waiting lookup reads: `pk:enrich:res:{request_id}`, for two minutes.
ENRICH_RESULT_KEY = "pk:enrich:res:{request_id}"
ENRICH_RESULT_TTL_MS = 120_000


class _ShortReads:
    """The site cache, giving its connection back after each read: a crawl holds none while it fetches."""

    def __init__(self, session: AsyncSession):
        self._session = session
        self._cache = PgSiteCache(session)

    async def get(self, url: str, *, need_text: bool = False, retry_blocked: bool = False) -> SiteResult | None:
        found = await self._cache.get(url, need_text=need_text, retry_blocked=retry_blocked)
        await self._session.rollback()
        return found

    async def put(self, result: SiteResult, *, browser: bool = False) -> None:
        await self._cache.put(result, browser=browser)


async def _wait_for_site(ctx: TaskContext, cache: _ShortReads, url: str, need_text: bool) -> SiteResult | None:
    """Take the site's in-flight lock, or the row another task wrote while this one waited."""
    runtime, key = ctx.runtime, url_key(url)
    owner = f"{ctx.search_id}:{ctx.lead_id}:{ctx.held.attempts}"
    while not await runtime.url_lock.acquire(key, owner):
        await asyncio.sleep(runtime.url_lock_wait_s)
        if site := await cache.get(url, need_text=need_text):
            return site

    async def unlock() -> None:
        await runtime.url_lock.release(key, owner)

    # Held until this task's transaction is over, so the next holder reads a committed row.
    ctx.on_exit.append(unlock)
    # The last holder may have committed between this task's read and its lock.
    return await cache.get(url, need_text=need_text)


async def _crawl(ctx: TaskContext) -> Done:
    runtime, given = ctx.runtime, ctx.held.input
    url, need_text = given["url"], bool(given.get("need_text"))
    cache = _ShortReads(ctx.session)

    site = await cache.get(url, need_text=need_text) or await _wait_for_site(ctx, cache, url, need_text)
    if site is not None:
        outcome = CrawlOutcome(site=site, cached=True)
    else:
        gate = runtime.gate.for_task()
        fetcher = runtime.make_fetcher(gate)
        # The gate spaces every request of a domain, so the site crawler adds no delay of its own.
        outcome = await crawl(
            url,
            cache=cache,
            fetcher=fetcher,
            robots=Robots(fetcher),
            need_text=need_text,
            delay=0,
            site_crawler=runtime.crawl_site,
        )
        if gate.starved:
            raise Defer(runtime.gate_defer)

    status = outcome.site.status
    counts = {"crawl_failed": 1} if status == "error" else {}
    return Done(
        result={"cached": outcome.cached, "status": status, "pages": outcome.site.pages},
        successors=graph.after_crawl(ctx.search_id, ctx.lead_id, crawl_failed=status == "error"),
        counts=counts,
    )


@tasks.task("crawl.lead")
async def crawl_lead(message: TaskMessage) -> None:
    await run_stage(message, _crawl, sessions=get_runtime().crawl_sessions)


def home_url(domain: str) -> str:
    """What a lookup of a bare domain crawls: its home page over https."""
    return f"https://{domain}/"


async def crawl_for_lookup(message: SiteCrawlMessage, runtime: Runtime) -> str:
    """Crawl a domain's home URL into `site_cache` for the single-record lookup, and tell the waiting
    request how it went. No task row: a lost message costs the caller one `202`.

    Returns the status signalled: ok, blocked, robots, error, or busy when another crawl of the
    site holds its lock or the domain's gate had no room."""
    url = home_url(message.domain)
    key, owner = url_key(url), f"enrich:{message.request_id}"
    status = "busy"
    if await runtime.url_lock.acquire(key, owner):
        try:
            gate = runtime.gate.for_task()
            fetcher = runtime.make_fetcher(gate)
            async with (runtime.crawl_sessions or runtime.sessions)() as session:
                outcome = await crawl(
                    url, cache=_ShortReads(session), fetcher=fetcher, robots=Robots(fetcher), delay=0, site_crawler=runtime.crawl_site
                )
                await session.commit()
            status = "busy" if gate.starved else outcome.site.status
        finally:
            await runtime.url_lock.release(key, owner)
    signal = json.dumps({"url_key": key, "status": status})
    await runtime.keys.put(ENRICH_RESULT_KEY.format(request_id=message.request_id), signal, ENRICH_RESULT_TTL_MS)
    return status


@tasks.task("crawl.site", message_type=SiteCrawlMessage)
async def crawl_site_for_lookup(message: SiteCrawlMessage) -> None:
    await crawl_for_lookup(message, get_runtime())
