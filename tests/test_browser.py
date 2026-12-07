import asyncio
import sys
from types import SimpleNamespace

import httpx
import pytest

from prospektor.core.models import Lead, SiteResult
from prospektor.core.store import CrawlCache
from prospektor.crawl import browser as browser_module
from prospektor.crawl.browser import BrowserTier, Rendered
from prospektor.crawl.detect import has_client_render_signal, is_js_shell
from prospektor.crawl.enrich import enrich_leads
from prospektor.crawl.fetch import Fetcher

URL = "http://smile.com.au/"
REAL = f'<html><body><a href="mailto:reception@smile.com.au">Email</a><p>{"Family dentist. " * 60}</p></body></html>'
CHALLENGE = '<html><meta http-equiv="refresh" content="0;/.well-known/sgcaptcha/?r=%2F"></html>'
SHELL = f'<html><body><div id="root"></div><script>{"render();" * 300}</script></body></html>'


class FakeTier:
    """Stands in for BrowserTier: serves canned renders and records what it was asked for."""

    def __init__(self, renders=None, available=True):
        self.renders = renders or {}
        self.available = available
        self.asked = []
        self.closed = False

    async def start(self):
        return self.available

    async def get(self, url):
        self.asked.append(url)
        return self.renders.get(url) if self.available else None

    async def aclose(self):
        self.closed = True


def fetcher_for(routes, hits=None, **options):
    def handler(request: httpx.Request) -> httpx.Response:
        if hits is not None:
            hits.append(request.url.path)
        status, body = routes.get(request.url.path, (404, "not found"))
        return httpx.Response(status, text=body, headers={"content-type": "text/html"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Fetcher(client=client, impersonate=False, retry_delay=0, **options)


def rendered(html, status=200):
    return Rendered(final_url=URL, status=status, html=html)


# Shell detection


def test_js_shell_detection_is_conservative():
    assert is_js_shell(SHELL)
    # Lots of markup, next to no words: a bundle-in-page app.
    assert is_js_shell(f"<html><body><script>{'x' * 50_000}</script><p>Loading</p></body></html>")
    # No mount, but nothing to read and far more code than text.
    assert is_js_shell(f"<html><body><script>{'boot();' * 400}</script></body></html>")
    assert not is_js_shell(REAL)
    assert not is_js_shell("<html>Welcome to Smile Dental</html>")
    # A real page that hosts a widget mount and ships heavy scripts is still a page.
    busy = f'<html><body><div id="app"></div><script>{"x" * 60_000}</script><p>{"Open six days. " * 80}</p></body></html>'
    assert not is_js_shell(busy) and has_client_render_signal(busy)


# Tier ordering


def test_browser_is_used_only_after_the_other_tiers_are_blocked():
    tier = FakeTier({URL: rendered(REAL)})
    hits = []
    fetcher = fetcher_for({"/": (403, ""), "/about": (200, REAL)}, hits, browser=tier)
    page = asyncio.run(fetcher.get(URL))
    assert page.ok and "reception@smile.com.au" in page.html and hits == ["/"]
    # An ordinary page never reaches the browser.
    assert asyncio.run(fetcher.get(URL + "about")).ok and tier.asked == [URL]


def test_browser_is_off_by_default():
    fetcher = fetcher_for({"/": (403, "")})
    assert asyncio.run(fetcher.get(URL)).blocked == "status_403"
    assert not fetcher.wants_browser and not asyncio.run(fetcher.browser_ready())


def test_page_still_showing_a_challenge_stays_blocked():
    tier = FakeTier({URL: rendered(CHALLENGE, status=202)})
    assert asyncio.run(fetcher_for({"/": (202, CHALLENGE)}, browser=tier).get(URL)).blocked == "bot_wall"


def test_js_shell_is_rendered_and_kept_when_the_render_fails():
    tier = FakeTier({URL: rendered(REAL)})
    assert "reception@smile.com.au" in asyncio.run(fetcher_for({"/": (200, SHELL)}, browser=tier).get(URL)).html
    # A render that is blocked or failed never replaces a page the plain tier could read.
    for render in (rendered("", status=403), None):
        page = asyncio.run(fetcher_for({"/": (200, SHELL)}, browser=FakeTier({URL: render})).get(URL))
        assert page.ok and page.html == SHELL


# Lazy import and graceful absence


def test_playwright_is_imported_lazily_and_its_absence_changes_nothing(tmp_path, monkeypatch):
    # None in sys.modules makes the import raise ImportError, as if the extra were not installed.
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.async_api", None)
    cache = CrawlCache(tmp_path / "crawl.sqlite")
    cache.put(SiteResult(url="http://cached.com/", status="blocked"))
    leads = [
        Lead(id="1", name="Smile Dental", lat=0, lng=0, website=URL, domain="smile.com.au"),
        Lead(id="2", name="Cached Dental", lat=0, lng=0, website="http://cached.com/", domain="cached.com"),
    ]
    hits, messages = [], []

    async def mx(domain):
        return True

    fetcher = fetcher_for({"/": (403, "")}, hits, browser=True)
    enriched, statuses = asyncio.run(
        enrich_leads(leads, cache, fetcher=fetcher, check_mx=mx, delay=0, on_status=messages.append)
    )
    assert statuses == {"blocked": 2}
    # The cached block was not retried, and the user is told why the tier did nothing.
    assert hits == ["/robots.txt", "/"] and any("Browser tier unavailable" in m for m in messages)


# Cached blocks


def test_cached_block_is_retried_once_when_the_browser_is_on(tmp_path):
    leads = [Lead(id="1", name="Smile Dental", lat=0, lng=0, website=URL, domain="smile.com.au")]
    cache = CrawlCache(tmp_path / "crawl.sqlite")
    cache.put(SiteResult(url=URL, status="blocked"))
    routes = {"/": (202, CHALLENGE)}

    async def mx(domain):
        return True

    def run(tier):
        fetcher = fetcher_for(routes, browser=tier) if tier else fetcher_for(routes)
        return asyncio.run(enrich_leads(leads, cache, fetcher=fetcher, check_mx=mx, delay=0))[0][0]

    assert run(None).crawl_status == "blocked"
    still_blocked = FakeTier({URL: rendered(CHALLENGE, status=202)})
    assert run(still_blocked).crawl_status == "blocked" and still_blocked.asked == [URL]
    # The browser has had its try, so the block is a cache hit again.
    again = FakeTier({URL: rendered(REAL)})
    assert run(again).crawl_status == "blocked" and again.asked == []
    assert cache.get(URL, retry_blocked=True).status == "blocked"


def test_cached_block_is_recovered_and_other_entries_are_untouched(tmp_path):
    leads = [Lead(id="1", name="Smile Dental", lat=0, lng=0, website=URL, domain="smile.com.au")]
    cache = CrawlCache(tmp_path / "crawl.sqlite")
    cache.put(SiteResult(url=URL, status="blocked"))
    cache.put(SiteResult(url="http://fine.com/", status="ok", text="hello"))
    cache.put(SiteResult(url="http://robots.com/", status="robots"))

    async def mx(domain):
        return True

    fetcher = fetcher_for({"/": (403, "")}, browser=FakeTier({URL: rendered(REAL)}))
    enriched, statuses = asyncio.run(enrich_leads(leads, cache, fetcher=fetcher, check_mx=mx, delay=0))
    assert statuses == {"ok": 1} and enriched[0].emails[0].value == "reception@smile.com.au"
    assert cache.get(URL, retry_blocked=True).status == "ok"
    assert cache.get("http://fine.com/", retry_blocked=True).status == "ok"
    assert cache.get("http://robots.com/", retry_blocked=True).status == "robots"


# The tier itself, against a fake Playwright


class FakePage:
    def __init__(self, script, hang=False):
        self._script = list(script)  # (status, html) per look at the page
        self._hang = hang
        self._handlers = []
        self.main_frame = object()
        self.url = URL
        self.closed = False

    def on(self, event, handler):
        self._handlers.append(handler)

    def _navigate(self, status):
        request = SimpleNamespace(is_navigation_request=lambda: True)
        for handler in self._handlers:
            handler(SimpleNamespace(status=status, request=request, frame=self.main_frame))

    async def goto(self, url, wait_until=None):
        if self._hang:
            await asyncio.sleep(3600)
        self._navigate(self._script[0][0])

    async def content(self):
        status, html = self._script[0]
        if len(self._script) > 1:
            self._script.pop(0)
            self._navigate(self._script[0][0])
        return html

    async def close(self):
        self.closed = True


class FakeBrowser:
    def __init__(self, script=(), hang=False, close_error=False):
        self.pages = []
        self.closed = self.stopped = False
        self._script, self._hang, self._close_error = script, hang, close_error
        self.active = self.peak = 0

    async def new_context(self):
        return self

    async def new_page(self):
        self.pages.append(FakePage(self._script, self._hang))
        return self.pages[-1]

    async def close(self):
        self.closed = True
        if self._close_error:
            raise RuntimeError("browser already gone")

    async def stop(self):
        self.stopped = True


def tier_for(fake, launches=None, **options):
    async def launch():
        if launches is not None:
            launches.append(1)
        return fake, fake

    return BrowserTier(launch=launch, **options)


@pytest.fixture(autouse=True)
def fast_polls(monkeypatch):
    monkeypatch.setattr(browser_module, "_POLL_SECONDS", 0)


def test_tier_waits_for_a_passive_challenge_to_resolve():
    fake = FakeBrowser([(202, CHALLENGE), (202, CHALLENGE), (200, REAL)])
    page = asyncio.run(tier_for(fake).get(URL))
    assert (page.status, page.html) == (200, REAL) and fake.pages[0].closed


def test_tier_gives_up_on_a_challenge_that_does_not_resolve():
    fake = FakeBrowser([(403, CHALLENGE)])
    page = asyncio.run(tier_for(fake, settle=0).get(URL))
    assert page.status == 403 and fake.pages[0].closed


def test_tier_does_not_wait_on_a_plain_refusal():
    fake = FakeBrowser([(403, "<html><h1>Forbidden</h1></html>")])
    # Waiting out the settle time would hit the page timeout and return nothing.
    assert asyncio.run(tier_for(fake, settle=5, timeout=1).get(URL)).status == 403


def test_tier_shares_one_browser_and_caps_concurrent_pages():
    fake = FakeBrowser([(200, REAL)])
    launches = []
    open_pages = []

    async def run():
        tier = tier_for(fake, launches, concurrency=2)
        new_page = fake.new_page

        async def counting_new_page():
            page = await new_page()
            open_pages.append(sum(not p.closed for p in fake.pages))
            await asyncio.sleep(0)
            return page

        fake.new_page = counting_new_page
        await asyncio.gather(*(tier.get(f"{URL}{n}") for n in range(8)))
        await tier.aclose()

    asyncio.run(run())
    assert launches == [1] and len(fake.pages) == 8 and max(open_pages) == 2


def test_page_timeout_returns_nothing_and_closes_the_page():
    fake = FakeBrowser([(200, REAL)], hang=True)
    assert asyncio.run(tier_for(fake, timeout=0.01).get(URL)) is None
    assert fake.pages[0].closed


def test_shutdown_closes_everything_even_when_closing_fails():
    fake = FakeBrowser([(200, REAL)], close_error=True)

    async def run():
        tier = tier_for(fake)
        await tier.get(URL)
        await tier.aclose()
        # Closed for good: nothing relaunches after shutdown.
        return await tier.get(URL)

    assert asyncio.run(run()) is None and fake.closed and fake.stopped


def test_fetcher_closes_the_browser_when_the_crawl_is_interrupted(tmp_path, monkeypatch):
    tier = FakeTier()
    leads = [Lead(id="1", name="Smile Dental", lat=0, lng=0, website=URL, domain="smile.com.au")]
    monkeypatch.setattr("prospektor.crawl.enrich.Fetcher", lambda browser: fetcher_for({}, browser=tier))

    async def interrupted(*args, **kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr("prospektor.crawl.enrich._crawl_sites", interrupted)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(enrich_leads(leads, CrawlCache(tmp_path / "crawl.sqlite"), browser=True))
    assert tier.closed


def test_failed_launch_cleans_up_and_is_not_retried():
    launches = []

    async def launch():
        launches.append(1)
        raise RuntimeError("Executable doesn't exist; run playwright install")

    async def run():
        tier = BrowserTier(launch=launch)
        return await tier.start(), await tier.get(URL), await tier.start()

    assert asyncio.run(run()) == (False, None, False) and launches == [1]
