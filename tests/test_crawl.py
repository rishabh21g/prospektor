import asyncio
import time

import httpx

from prospektor.core.models import Contact, Lead, SiteResult
from prospektor.core.store import CrawlCache
from prospektor.crawl.detect import block_reason
from prospektor.crawl.enrich import enrich_leads
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots
from prospektor.crawl.site import crawl_site

SITE = {
    "/robots.txt": (200, "User-agent: *\nDisallow: /private"),
    "/": (200, '<a href="/contact">Contact us</a><a href="/private/about">About</a><a href="tel:0255509094">Call</a>'),
    "/contact": (200, '<a href="mailto:reception@smile.com.au">Email</a>'),
    "/private/about": (200, '<a href="mailto:secret@smile.com.au">Email</a>'),
}


def fetcher_for(routes, hits=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if hits is not None:
            hits.append(request.url.path)
        if request.url.host == "dead.example":
            raise httpx.ConnectError("no such host")
        status, body = routes.get(request.url.path, (404, "not found"))
        return httpx.Response(status, text=body, headers={"content-type": "text/html"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return Fetcher(client=client, impersonate=False, retry_delay=0)


def crawl(url, routes):
    fetcher = fetcher_for(routes)
    return asyncio.run(crawl_site(url, fetcher, Robots(fetcher), delay=0))


def test_block_reason():
    assert block_reason(403, b"") == "status_403"
    assert block_reason(200, b"<html><div id=\"challenge-form\"></div></html>") == "bot_wall"
    assert block_reason(200, b"<html>" + b"A long article that mentions captcha. " * 1000 + b"</html>") is None
    assert block_reason(200, b"<html>Welcome to Smile Dental</html>") is None
    assert block_reason(202, b'<meta http-equiv="refresh" content="0;/.well-known/sgcaptcha/?r=%2F">') == "bot_wall"


def test_crawl_follows_contact_page_and_respects_robots():
    result = crawl("http://smile.com.au/", SITE)
    assert result.status == "ok" and result.pages == 2
    assert [e.value for e in result.emails] == ["reception@smile.com.au"]
    assert [p.value for p in result.phones] == ["0255509094"]
    # Text of both fetched pages, and nothing from the page robots.txt disallows.
    assert result.text == "Contact us About Call\n\nEmail"


def test_site_text_shares_the_budget_between_pages():
    long_site = {**SITE, "/": (200, f'<a href="/contact">Contact</a><p>{"home " * 2000}</p>'),
                 "/contact": (200, f'<p>{"reach " * 2000}</p>')}  # fmt: skip
    home, contact = crawl("http://smile.com.au/", long_site).text.split("\n\n")
    assert len(home) == len(contact) == 2000 and "home" in home and "reach" in contact


def test_crawl_outcomes():
    assert crawl("http://smile.com.au/", {**SITE, "/": (403, "")}).status == "blocked"
    assert crawl("http://smile.com.au/", {**SITE, "/robots.txt": (200, "User-agent: *\nDisallow: /")}).status == "robots"
    assert crawl("http://smile.com.au/", {**SITE, "/robots.txt": (404, "")}).status == "ok"
    assert crawl("http://dead.example/", SITE).status == "error"


def test_enrich_merges_checks_mx_and_caches(tmp_path):
    leads = [
        Lead(id="1", name="Smile Dental", lat=0, lng=0, website="http://smile.com.au/", domain="smile.com.au",
             country="AU", phones=[Contact(value="+61255509094")]),
        Lead(id="2", name="No Site Dental", lat=0, lng=0),
    ]  # fmt: skip
    cache = CrawlCache(tmp_path / "crawl.sqlite")
    hits = []

    async def mx(domain):
        return domain == "smile.com.au"

    def run():
        return asyncio.run(enrich_leads(leads, cache, fetcher=fetcher_for(SITE, hits), check_mx=mx, delay=0))

    enriched, statuses = run()
    assert statuses == {"ok": 1}
    email = enriched[0].emails[0]
    assert (email.value, email.source, email.mx) == ("reception@smile.com.au", "crawl", True)
    assert enriched[0].phones[0].confirmed
    assert enriched[1].crawl_status is None

    assert enriched[0].site_text == "Contact us About Call\n\nEmail" and enriched[1].site_text is None

    hits.clear()
    again, _ = run()
    assert hits == [] and again[0].emails[0].value == "reception@smile.com.au"


def test_entry_cached_without_text_is_recrawled_only_when_text_is_needed(tmp_path):
    leads = [Lead(id="1", name="Smile Dental", lat=0, lng=0, website="http://smile.com.au/", domain="smile.com.au")]
    cache = CrawlCache(tmp_path / "crawl.sqlite")
    # What a result stored before text capture looks like: no "text" key at all.
    cache._db.execute(
        "INSERT INTO crawl VALUES (?, ?, ?)",
        ("http://smile.com.au/", time.time(), '{"url": "http://smile.com.au/", "status": "ok", "pages": 2}'),
    )
    cache.put(SiteResult(url="http://blocked.com/", status="blocked"))
    hits = []

    async def mx(domain):
        return True

    def run(**options):
        fetcher = fetcher_for(SITE, hits)
        return asyncio.run(enrich_leads(leads, cache, fetcher=fetcher, check_mx=mx, delay=0, **options))[0]

    assert run()[0].site_text is None and hits == []
    assert run(need_text=True)[0].site_text.startswith("Contact us") and hits
    hits.clear()
    assert run(need_text=True)[0].site_text.startswith("Contact us") and hits == []
    # A failed crawl has no text to wait for, so it stays cached either way.
    assert cache.get("http://blocked.com/", need_text=True).status == "blocked"


def test_a_malformed_url_does_not_fail_the_run(tmp_path):
    leads = [Lead(id="1", name="Odd Dental", lat=0, lng=0, website="http://[grw id=10149]/", domain="odd.com")]
    cache = CrawlCache(tmp_path / "crawl.sqlite")
    enriched, statuses = asyncio.run(enrich_leads(leads, cache, fetcher=fetcher_for(SITE), delay=0))
    assert statuses == {"error": 1} and enriched[0].crawl_status == "error"


def test_connect_error_is_retried_once():
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        if len(attempts) == 1:
            raise httpx.ConnectError("nodename nor servname provided")
        return httpx.Response(200, text="<html>Welcome</html>")

    fetcher = Fetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry_delay=0)
    page = asyncio.run(fetcher.get_plain("http://smile.com.au/"))
    assert page.ok and len(attempts) == 2
