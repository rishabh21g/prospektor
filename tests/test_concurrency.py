"""What runs at the same time, what never does, and what is done once however many ask."""

import asyncio
import threading
from pathlib import Path

import httpx
import pytest
from test_stages import SEARCH, FakePlaces, MemorySites, MemoryVerifications, dataset_lead, make_ports, mx_is_fine

from prospektor.core.models import Contact, SiteResult
from prospektor.core.once import Once
from prospektor.crawl.enrich import CONCURRENT_DOMAINS
from prospektor.crawl.fetch import Fetcher
from prospektor.crawl.robots import Robots
from prospektor.discovery import geocode
from prospektor.pipeline import local
from prospektor.pipeline.local_ports import FileGeocodeCache, MemoryScratch
from prospektor.pipeline.models import Checked, Place, Tally
from prospektor.pipeline.stages.enrich import enrich
from prospektor.pipeline.stages.plan import plan
from prospektor.pipeline.verification import EmailChecker
from prospektor.verify.provider import VerifierError, VerifierRejected
from prospektor.verify.run import CONCURRENT_LOOKUPS, ask


class InFlight:
    """Counts the callers inside it, and lets the others run while one is in."""

    def __init__(self):
        self.now = self.most = 0

    async def __aenter__(self):
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            for _ in range(3):
                await asyncio.sleep(0)
        except BaseException:
            self.now -= 1
            raise

    async def __aexit__(self, *error):
        self.now -= 1


# Once per key


def test_once_computes_a_key_once_for_callers_that_ask_together():
    computed = []

    async def compute():
        computed.append(1)
        await asyncio.sleep(0)
        return "value"

    async def run():
        once = Once()
        return await asyncio.gather(*(once.get("key", compute) for _ in range(5))), await once.get("key", compute)

    assert asyncio.run(run()) == (["value"] * 5, "value") and computed == [1]


def test_once_does_not_keep_a_failure_and_a_cancelled_caller_takes_nobody_with_it():
    attempts = []

    async def compute():
        attempts.append(1)
        await asyncio.sleep(0.01)
        if len(attempts) == 2:
            raise OSError("no answer")
        return "value"

    async def run():
        once = Once()
        callers = [asyncio.ensure_future(once.get("key", compute)) for _ in range(3)]
        await asyncio.sleep(0)
        callers[0].cancel()
        return await asyncio.gather(*callers, return_exceptions=True)

    cancelled, failed, answer = asyncio.run(run())
    # One attempt at a time: the second caller's failure is its own, and the third tries again.
    assert isinstance(cancelled, asyncio.CancelledError) and isinstance(failed, OSError) and answer == "value"
    assert len(attempts) == 3


def counting_fetcher(hits):
    async def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.path)
        await asyncio.sleep(0)
        return httpx.Response(200, text="User-agent: *\nDisallow: /private", headers={"content-type": "text/plain"})

    return Fetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), impersonate=False, retry_delay=0)


def test_a_page_asked_for_by_several_callers_at_once_is_fetched_once():
    hits = []

    async def run():
        fetcher = counting_fetcher(hits)
        pages = await asyncio.gather(*(fetcher.get("http://smile.com.au/contact") for _ in range(5)))
        return pages, await fetcher.get("http://smile.com.au/contact")

    pages, again = asyncio.run(run())
    assert hits == ["/contact"] and all(page is again for page in pages)


def test_robots_asked_about_one_origin_by_several_callers_is_fetched_once():
    hits = []

    async def run():
        robots = Robots(counting_fetcher(hits))
        paths = ["", "contact", "private/about", "about", "team"]
        return await asyncio.gather(*(robots.status(f"http://smile.com.au/{path}") for path in paths))

    assert asyncio.run(run()) == ["allowed", "allowed", "disallowed", "allowed", "allowed"]
    assert hits == ["/robots.txt"]


# The verifier


class SlowVerifier:
    name = "fake"

    def __init__(self, error=None):
        self.asked, self.flight, self.error = [], InFlight(), error

    async def verify(self, email):
        self.asked.append(email)
        async with self.flight:
            if self.error:
                raise self.error
            return "ok"

    async def aclose(self):
        pass


def test_an_address_shared_by_leads_enriched_together_is_verified_once(tmp_path):
    verifier = SlowVerifier()
    search = SEARCH.model_copy(update={"verify": True})
    shared = Contact(value="info@smile.com.au")
    leads = [dataset_lead(str(n), emails=[shared, Contact(value=f"desk{n}@smile.com.au")]) for n in range(30)]

    async def run():
        ports = make_ports(tmp_path, emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0))
        await ports.leads.add(search.id, leads)
        return await asyncio.gather(*(enrich(search, lead.id, ports) for lead in leads))

    outcomes = asyncio.run(run())
    assert sorted(verifier.asked) == sorted({"info@smile.com.au"} | {f"desk{n}@smile.com.au" for n in range(30)})
    assert verifier.flight.most == CONCURRENT_LOOKUPS
    assert all(outcome.verification["info@smile.com.au"] == "verifier" for outcome in outcomes)


def test_a_refusal_stops_every_lookup_still_waiting_and_is_recorded_once():
    verifier = SlowVerifier(error=VerifierRejected("insufficient credits"))

    async def run():
        checker = EmailChecker(verifier, MemoryVerifications(), retry_delay=0)
        return checker, await asyncio.gather(*(checker.check(f"a{n}@smile.com.au") for n in range(30)))

    checker, answers = asyncio.run(run())
    # Only the lookups already in flight when the first refusal came back were sent.
    assert len(verifier.asked) == CONCURRENT_LOOKUPS and checker.rejected == ["insufficient credits"]
    assert answers == [Checked(status="unknown", origin="failed")] * 30


def test_a_lookup_waiting_to_retry_does_not_ask_again_after_a_refusal():
    asked = []

    class Verifier:
        name = "fake"

        async def verify(self, email):
            asked.append(email)
            if email == "slow@smile.com.au":
                raise VerifierError("timeout", retry=True)
            raise VerifierRejected("insufficient credits")

    async def run():
        rejected = []
        answers = await asyncio.gather(
            ask("slow@smile.com.au", Verifier(), rejected, retry_delay=0.01),
            ask("info@smile.com.au", Verifier(), rejected, retry_delay=0.01),
        )
        return answers, rejected

    assert asyncio.run(run()) == ([None, None], ["insufficient credits"])
    assert asked == ["slow@smile.com.au", "info@smile.com.au"]


# The stages


def test_enrich_asks_dns_and_the_verifier_at_the_same_time(tmp_path):
    flight = InFlight()

    async def check_mx(domain):
        async with flight:
            return True

    class Checks:
        rejected = []

        async def check(self, address):
            async with flight:
                return Checked(status="ok", origin="verifier")

    search = SEARCH.model_copy(update={"verify": True})

    async def run():
        ports = make_ports(tmp_path, check_mx=check_mx, emails=Checks())
        await ports.leads.add(search.id, [dataset_lead()])
        return await enrich(search, "1", ports), await ports.leads.get(search.id, "1")

    outcome, lead = asyncio.run(run())
    assert flight.most == 2
    assert [(email.mx, email.verification) for email in lead.emails] == [(True, "ok")]
    assert outcome.verification == {"info@smile.com.au": "verifier"}


def test_plan_asks_the_geocoder_and_the_release_catalog_at_the_same_time(tmp_path, monkeypatch):
    # Each side waits for the other to arrive; one after the other, the wait times out.
    both = threading.Barrier(2, timeout=5)

    def lookup(query):
        both.wait()
        return {"name": "Sydney, NSW", "lat": -33.87, "lng": 151.21, "bbox": {"west": 151, "south": -34, "east": 152, "north": -33}}

    class Places(FakePlaces):
        def release(self):
            both.wait()
            return super().release()

    monkeypatch.setattr(geocode, "lookup", lookup)
    search = SEARCH.model_copy(update={"region": "Sydney NSW", "radius_km": None})
    ports = make_ports(tmp_path, places=Places(local=False))
    the_plan = asyncio.run(plan(search, ports))

    assert (the_plan.region.name, the_plan.releases) == ("Sydney, NSW", {"overture": "2026-09-23.1"})
    assert ports.events.types == ["search.started", "plan.region", "stage.started", "plan.categories", "plan.sources"]


def test_geocode_cache_file_is_replaced_whole_or_not_at_all(tmp_path, monkeypatch):
    place = Place(name="Sydney, NSW", lat=-33.87, lng=151.21, bbox={"west": 151, "south": -34, "east": 152, "north": -33})
    cache = FileGeocodeCache(tmp_path)
    asyncio.run(cache.put("sydney nsw", place))
    write_text = Path.write_text

    def torn(self, text, *args, **kwargs):
        write_text(self, text[: len(text) // 2])
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", torn)
    with pytest.raises(OSError):
        asyncio.run(cache.put("perth wa", place))

    # A write that stops halfway leaves the file other searches are reading as it was.
    assert asyncio.run(cache.get("sydney nsw")) == place and asyncio.run(cache.get("perth wa")) is None
    assert [path.name for path in tmp_path.iterdir() if path.name.startswith("geocode")] == ["geocode.json"]


# The local runner


def test_each_keeps_the_order_of_its_items_and_its_bound():
    flight = InFlight()

    async def work(n):
        async with flight:
            # The last items finish first.
            await asyncio.sleep((20 - n) / 1000)
            return n

    assert asyncio.run(local._each(list(range(20)), work, 4)) == list(range(20))
    assert flight.most == 4


def test_each_stops_the_others_before_it_passes_a_failure_on():
    flight = InFlight()

    async def work(n):
        async with flight:
            if n == 0:
                raise RuntimeError("the cache is gone")
            await asyncio.sleep(60)

    async def run():
        with pytest.raises(RuntimeError, match="the cache is gone"):
            await local._each(list(range(10)), work, 5)
        return flight.now

    assert asyncio.run(run()) == 0


def test_mx_is_asked_once_per_domain_and_a_bounded_number_at_a_time():
    asked, flight = [], InFlight()

    async def check(domain):
        asked.append(domain)
        async with flight:
            return True

    async def run():
        check_mx = local._once(check, concurrency=3)
        return await asyncio.gather(*(check_mx(f"d{n % 10}.com.au") for n in range(30)))

    assert asyncio.run(run()) == [True] * 30
    assert sorted(asked) == sorted(f"d{n}.com.au" for n in range(10)) and flight.most == 3


class FakeFetcher:
    """Stands in for Fetcher in the runner; `busy` is the crawls still running when it was closed."""

    wants_browser = False

    def __init__(self, flight):
        self.flight, self.busy = flight, None

    async def browser_ready(self):
        return False

    async def aclose(self):
        self.busy = self.flight.now


def site_leads():
    """40 domains; ten have a second site on a subdomain, and five have two leads on one site."""
    leads = [dataset_lead(f"a{n}", website=f"http://d{n}.com.au/", domain=f"d{n}.com.au") for n in range(40)]
    leads += [dataset_lead(f"b{n}", website=f"http://north.d{n}.com.au/", domain=f"d{n}.com.au") for n in range(10)]
    leads += [dataset_lead(f"c{n}", website=f"http://d{n}.com.au/", domain=f"d{n}.com.au") for n in range(5)]
    return leads


def test_the_runner_crawls_twenty_domains_at_a_time_and_never_one_domain_twice_at_once(tmp_path):
    crawled, flight, per_domain = [], InFlight(), {}

    async def crawl_site(url, fetcher, robots, delay):
        domain = url.split("//")[1].removeprefix("north.").rstrip("/")
        crawled.append(url)
        per_domain[domain] = per_domain.get(domain, 0) + 1
        assert per_domain[domain] == 1, f"{domain} was crawled by two workers at once"
        async with flight:
            # Sites answer in no particular order.
            await asyncio.sleep((len(url) * 7 % 5) / 1000)
        per_domain[domain] -= 1
        if domain == "d7.com.au":
            raise ValueError("odd response")
        return SiteResult(url=url, status="ok")

    leads = site_leads()
    parts = local.Parts(crawl_site=crawl_site, crawl_delay=0)

    async def run():
        ports = make_ports(tmp_path)
        return await local._crawl_all(SEARCH, leads, ports, FakeFetcher(flight), parts)

    statuses = asyncio.run(run())
    urls = list(dict.fromkeys(lead.website for lead in leads))
    assert flight.most == CONCURRENT_DOMAINS
    # Every distinct site once, and one bad site fails nothing but itself.
    assert sorted(crawled) == sorted(urls) and len(urls) == 50
    assert list(statuses) == urls
    assert {url for url, status in statuses.items() if status == "error"} == {"http://d7.com.au/", "http://north.d7.com.au/"}


def test_the_runner_reads_the_site_cache_and_merges_leads_concurrently(tmp_path):
    reads, merges = InFlight(), InFlight()

    class SlowSites(MemorySites):
        async def get(self, url, **options):
            async with reads:
                return await super().get(url, **options)

    class SlowScratch(MemoryScratch):
        async def postcodes(self, search_id):
            async with merges:
                return await super().postcodes(search_id)

    leads = [dataset_lead(f"{n}", website=f"http://d{n}.com.au/", domain=f"d{n}.com.au") for n in range(80)]
    sites = SlowSites(*(SiteResult(url=lead.website, status="ok") for lead in leads))
    fetcher = FakeFetcher(InFlight())
    parts = local.Parts(make_fetcher=lambda browser: fetcher, crawl_delay=0)
    tally = Tally()

    async def run():
        ports = make_ports(tmp_path, sites=sites, scratch=SlowScratch())
        await ports.leads.add(SEARCH.id, leads)
        await local._crawl_and_merge(SEARCH, ports, tally, parts)
        return await ports.leads.list(SEARCH.id)

    merged = asyncio.run(run())
    assert reads.most == merges.most == local._STORE_CONCURRENCY
    assert [lead.id for lead in merged] == [lead.id for lead in leads]
    assert {lead.crawl_status for lead in merged} == {"ok"} and tally.crawl_statuses == {"ok": 80}


def test_cached_verifications_are_counted_with_concurrent_reads(tmp_path):
    flight = InFlight()

    class SlowVerifications(MemoryVerifications):
        async def get(self, email):
            async with flight:
                return await super().get(email)

    leads = [dataset_lead(f"{n}", emails=[Contact(value=f"a{n}@smile.com.au")]) for n in range(80)]
    cache = SlowVerifications()
    cache.rows = {f"a{n}@smile.com.au": "ok" for n in range(30)}
    ports = make_ports(tmp_path)
    asyncio.run(local._announce_verification(SEARCH, leads, cache, ports))

    started = ports.events.events[-1]
    assert (started.stage, started.total, started.cached) == ("verify", 50, 30)
    assert flight.most == local._STORE_CONCURRENCY


def hanging_runner(tmp_path, sites=None):
    flight, crawling = InFlight(), asyncio.Event()

    async def crawl_site(url, fetcher, robots, delay):
        async with flight:
            if "d0." in url:
                return SiteResult(url=url, status="ok")
            crawling.set()
            await asyncio.sleep(60)

    fetcher = FakeFetcher(flight)
    parts = local.Parts(make_fetcher=lambda browser: fetcher, crawl_site=crawl_site, check_mx=mx_is_fine, crawl_delay=0)
    leads = [dataset_lead(f"{n}", website=f"http://d{n}.com.au/", domain=f"d{n}.com.au") for n in range(5)]

    async def start():
        ports = make_ports(tmp_path, **({"sites": sites} if sites else {}))
        await ports.leads.add(SEARCH.id, leads)
        return asyncio.ensure_future(local._crawl_and_merge(SEARCH, ports, Tally(), parts)), crawling

    return fetcher, start


def test_an_interrupted_crawl_stops_every_site_before_the_fetcher_is_closed(tmp_path):
    fetcher, start = hanging_runner(tmp_path)

    async def run():
        search, crawling = await start()
        await crawling.wait()
        search.cancel()
        with pytest.raises(asyncio.CancelledError):
            await search

    asyncio.run(run())
    assert fetcher.busy == 0


def test_a_failure_that_ends_the_search_stops_the_other_sites_before_the_fetcher_is_closed(tmp_path):
    class BrokenSites(MemorySites):
        async def put(self, result, *, browser=False):
            raise RuntimeError("the cache is gone")

    fetcher, start = hanging_runner(tmp_path, BrokenSites())

    async def run():
        search, _ = await start()
        with pytest.raises(RuntimeError, match="the cache is gone"):
            await search

    asyncio.run(run())
    assert fetcher.busy == 0
