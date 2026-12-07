import asyncio

import pytest
from test_crawl import SITE, fetcher_for
from test_pipeline import (  # noqa: F401  (fixture: a home with a local Overture cache)
    FakeVerifier,
    home,
)

from prospektor.ai.client import AIUsage
from prospektor.core.models import Contact, Found, Lead, SiteResult
from prospektor.core.suppression import Suppression
from prospektor.crawl.robots import Robots
from prospektor.discovery import geocode
from prospektor.discovery.categories import UnknownCategory
from prospektor.pipeline.local import Parts, run_local
from prospektor.pipeline.local_ports import FileGeocodeCache, MemoryLeads, MemoryScratch
from prospektor.pipeline.models import Place, Search, Tally
from prospektor.pipeline.ports import AiSteps, Ports
from prospektor.pipeline.stages.crawl import crawl
from prospektor.pipeline.stages.enrich import enrich
from prospektor.pipeline.stages.finalize import finalize
from prospektor.pipeline.stages.merge import merge
from prospektor.pipeline.stages.opener import opener
from prospektor.pipeline.stages.plan import plan
from prospektor.pipeline.stages.resolve import resolve
from prospektor.pipeline.stages.score import score
from prospektor.pipeline.verification import EmailChecker
from prospektor.verify.provider import VerifierRejected

URL = "http://smile.com.au/"
SEARCH = Search(id="srch_1", category="dentist", region="-33.8688,151.2093", radius_km=5)


def dataset_lead(lead_id="1", **fields) -> Lead:
    defaults = dict(
        name="Smile Dental", lat=-33.8688, lng=151.2093, website=URL, domain="smile.com.au", country="AU",
        postcode="2000", locality="Sydney", confidence=0.9,
        phones=[Contact(value="+61255509094", fetched="2026-09-23")],
        emails=[Contact(value="info@smile.com.au", kind="generic", fetched="2026-09-23")],
    )  # fmt: skip
    return Lead(id=lead_id, **defaults | fields)


class FakePlaces:
    source = "overture"

    def __init__(self, leads=(), postcodes=None, local=True):
        self.leads, self.postcodes, self.local = list(leads), postcodes or {}, local

    def release(self):
        return "2026-09-23.1"

    def is_local(self, bbox, release):
        return self.local

    def vocabulary(self, bbox, release):
        return {"dental_clinic", "cafe"}

    def candidates(self, bbox, release, categories, min_confidence):
        return [lead for lead in self.leads if lead.confidence >= min_confidence]

    def place_postcodes(self, bbox, release):
        return self.postcodes


class MemorySites:
    def __init__(self, *results):
        self.rows = {result.url: result for result in results}

    async def get(self, url, *, need_text=False, retry_blocked=False):
        return self.rows.get(url)

    async def put(self, result, *, browser=False):
        self.rows[result.url] = result


class MemoryVerifications:
    def __init__(self):
        self.rows = {}

    async def get(self, email):
        return self.rows.get(email)

    async def put(self, email, provider, status):
        self.rows[email] = status


class Recorder:
    def __init__(self):
        self.events = []

    async def emit(self, search_id, event):
        self.events.append(event)

    @property
    def types(self):
        return [event.type for event in self.events]


async def mx_is_fine(domain):
    return True


def make_ports(tmp_path, *leads, **overrides) -> Ports:
    fields = dict(
        leads=MemoryLeads(),
        sites=MemorySites(),
        geocodes=FileGeocodeCache(tmp_path),
        places=FakePlaces(leads),
        suppression=Suppression(tmp_path),
        scratch=MemoryScratch(),
        events=Recorder(),
        check_mx=mx_is_fine,
    )
    return Ports(**fields | overrides)


def stored(ports, lead_id="1", search=SEARCH) -> Lead:
    return asyncio.run(ports.leads.get(search.id, lead_id))


def with_leads(tmp_path, *leads, **overrides) -> Ports:
    ports = make_ports(tmp_path, **overrides)
    asyncio.run(ports.leads.add(SEARCH.id, list(leads)))
    return ports


SITE_RESULT = SiteResult(
    url=URL,
    status="ok",
    emails=[Found(value="reception@smile.com.au", page=URL + "contact", method="mailto")],
    phones=[Found(value="0255509094", page=URL, method="tel")],
    text="We do implants.",
    fetched="2026-10-04",
)

# Plan


def test_plan_pins_the_release_and_emits_typed_events(tmp_path):
    ports = make_ports(tmp_path, places=FakePlaces(local=False))
    the_plan = asyncio.run(plan(SEARCH, ports))

    assert the_plan.categories == ["dental_clinic"] and the_plan.releases == {"overture": "2026-09-23.1"}
    assert (the_plan.region.lat, the_plan.region.radius_km) == (-33.8688, 5)
    assert ports.events.types == [
        "search.started", "plan.region", "stage.started", "plan.categories", "plan.sources",
    ]  # fmt: skip
    assert ports.events.events[2].stage == "download"


def test_plan_geocodes_a_name_once_and_caches_it(tmp_path, monkeypatch):
    asked = []

    def lookup(query):
        asked.append(query)
        return {"name": "Sydney, NSW", "lat": -33.87, "lng": 151.21, "bbox": {"west": 151, "south": -34, "east": 152, "north": -33}}

    monkeypatch.setattr(geocode, "lookup", lookup)
    search = SEARCH.model_copy(update={"region": "Sydney NSW", "radius_km": None})
    regions = [asyncio.run(plan(search, make_ports(tmp_path))).region for _ in range(2)]

    assert asked == ["Sydney NSW"] and regions[0] == regions[1]
    assert (regions[0].name, regions[0].bbox.west) == ("Sydney, NSW", 151)
    # The file is the one `geocode.geocode()` reads.
    assert geocode.geocode("sydney nsw", tmp_path)["name"] == "Sydney, NSW"
    assert asyncio.run(FileGeocodeCache(tmp_path).get("sydney nsw")) == Place.model_validate(lookup("x"))


def test_plan_fails_the_search_on_an_unknown_category(tmp_path):
    with pytest.raises(UnknownCategory):
        asyncio.run(plan(SEARCH.model_copy(update={"category": "zzzz"}), make_ports(tmp_path)))


# Resolve

CANDIDATES = [
    dataset_lead("1"),
    dataset_lead("2", name="Bay Dental", website="https://baydental.com.au", domain="baydental.com.au", confidence=0.7,
                 lat=-33.86, lng=151.23, phones=[],
                 emails=[Contact(value="jane.smith@baydental.com.au", kind="personal"),
                         Contact(value="reception@baydental.com.au", kind="generic")]),
    dataset_lead("3", name="Far Away Dental", website=None, domain=None, lat=-33.87, lng=151.50, phones=[], emails=[]),
    dataset_lead("4", name="Gone Dental", website="https://gone.com.au", domain="gone.com.au", confidence=0.8,
                 lat=-33.85, lng=151.20, phones=[], emails=[]),
]  # fmt: skip


def resolved(tmp_path, search=SEARCH, postcodes=None):
    ports = make_ports(tmp_path, places=FakePlaces(CANDIDATES, postcodes))
    the_plan = asyncio.run(plan(search, ports))
    return ports, the_plan, asyncio.run(resolve(search, the_plan, ports))


def test_resolve_stores_leads_in_confidence_order_after_the_rules(tmp_path):
    Suppression(tmp_path).add("gone.com.au")
    ports, _, outcome = resolved(tmp_path)

    assert outcome.found == 3  # the radius took one out before anything was counted
    assert outcome.lead_ids == ["1", "2"] == [lead.id for lead in asyncio.run(ports.leads.list(SEARCH.id))]
    assert (outcome.removed.leads, outcome.removed.personal_emails) == (1, 1)
    assert (outcome.emails_before_crawl, outcome.phones_before_crawl) == (2, 1)
    assert [email.value for email in stored(ports, "2").emails] == ["reception@baydental.com.au"]
    found = ports.events.events[-1]
    assert (found.type, found.found, found.leads, found.by_source) == ("discover.completed", 3, 2, {"overture": 3})


def test_resolve_applies_the_limit_after_the_rules(tmp_path):
    Suppression(tmp_path).add("smile.com.au")
    _, _, outcome = resolved(tmp_path, SEARCH.model_copy(update={"limit": 1}))
    assert outcome.lead_ids == ["4"]


def test_resolve_twice_adds_nothing_and_keeps_what_later_stages_wrote(tmp_path):
    ports, the_plan, first = resolved(tmp_path, postcodes={"sydney": {"2000"}})
    asyncio.run(ports.leads.set_score(SEARCH.id, "1", score=80, reasons=["fits"], signals=None))
    again = asyncio.run(resolve(SEARCH, the_plan, ports))

    assert again == first
    assert [lead.id for lead in asyncio.run(ports.leads.list(SEARCH.id))] == ["1", "4", "2"]
    assert stored(ports).icp_score == 80
    assert asyncio.run(ports.scratch.postcodes(SEARCH.id)) == {"sydney": {"2000"}}


# Crawl and merge


def crawl_once(sites, hits=None, url=URL, **options):
    fetcher = fetcher_for(SITE, hits)
    return asyncio.run(crawl(url, cache=sites, fetcher=fetcher, robots=Robots(fetcher), delay=0, **options))


def test_crawl_writes_the_site_cache_and_never_a_lead(tmp_path):
    ports = with_leads(tmp_path, dataset_lead())
    before = stored(ports)
    outcome = crawl_once(ports.sites)

    assert not outcome.cached and outcome.site.status == "ok"
    assert [found.value for found in ports.sites.rows[URL].emails] == ["reception@smile.com.au"]
    # The crawl has no lead store to write to; the lead is exactly as resolve left it.
    assert stored(ports) == before and stored(ports).crawl_status is None


def test_crawl_twice_fetches_once(tmp_path):
    sites, hits = MemorySites(), []
    first = crawl_once(sites, hits)
    fetched = list(hits)
    again = crawl_once(sites, hits)

    assert fetched and hits == fetched
    assert again.cached and again.site == first.site


def test_a_crawl_error_is_reported_and_not_cached():
    sites = MemorySites()
    assert crawl_once(sites, url="http://dead.example/").site.status == "error"
    assert crawl_once(sites, url="http://[grw id=10149]/").site.status == "error"
    assert sites.rows == {}


def test_merge_writes_crawled_contacts_with_where_they_came_from(tmp_path):
    ports = with_leads(tmp_path, dataset_lead(), sites=MemorySites(SITE_RESULT))
    outcome = asyncio.run(merge(SEARCH, "1", ports))
    lead = stored(ports)

    assert outcome.crawl_status == lead.crawl_status == "ok" and lead.site_text == "We do implants."
    info, reception = lead.emails
    assert (info.value, info.source, info.confirmed, info.fetched) == ("info@smile.com.au", "overture", False, "2026-09-23")
    assert (reception.value, reception.source, reception.page, reception.fetched) == (
        "reception@smile.com.au", "crawl", URL + "contact", "2026-10-04",
    )  # fmt: skip
    # The dataset's phone was also on the site, so it is as fresh as the crawl.
    assert (lead.phones[0].confirmed, lead.phones[0].fetched) == (True, "2026-10-04")


def test_merge_twice_gives_the_same_lead_and_keeps_later_answers(tmp_path):
    ports = with_leads(tmp_path, dataset_lead(), sites=MemorySites(SITE_RESULT))
    asyncio.run(merge(SEARCH, "1", ports))
    once = stored(ports)
    checked = [email.model_copy(update={"mx": True, "verification": "ok"}) for email in once.emails]
    asyncio.run(ports.leads.set_emails(SEARCH.id, "1", checked))
    asyncio.run(merge(SEARCH, "1", ports))

    assert stored(ports) == once.model_copy(update={"emails": checked})
    assert stored(ports).site_text == once.site_text


def test_merge_applies_sibling_and_suppression_rules_to_crawled_emails(tmp_path):
    crawled = ["perth@smile.com.au", "owner@gmail.com", "jane.smith@smile.com.au"]
    site = SiteResult(url=URL, status="ok", emails=[Found(value=v, page=URL, method="mailto") for v in crawled])
    Suppression(tmp_path).add("owner@gmail.com")
    lead = dataset_lead(emails=[Contact(value="sydney@smile.com.au")])
    ports = with_leads(tmp_path, lead, sites=MemorySites(site))
    asyncio.run(ports.scratch.save_postcodes(SEARCH.id, {"sydney": {"2000"}, "perth": {"6000"}}))
    outcome = asyncio.run(merge(SEARCH, "1", ports))

    assert [email.value for email in stored(ports).emails] == ["sydney@smile.com.au"]
    assert (outcome.removed.suppressed_emails, outcome.removed.personal_emails) == (1, 1)


def test_merge_without_a_cached_site_records_a_crawl_error(tmp_path):
    ports = with_leads(tmp_path, dataset_lead(), dataset_lead("2", website="https://facebook.com/smile", domain=None))
    assert asyncio.run(merge(SEARCH, "1", ports)).crawl_status == "error"
    assert stored(ports).crawl_status == "error" and stored(ports).emails == dataset_lead().emails

    # A failed crawl wins over an older cached row, and a lead with no site of its own is left alone.
    ports.sites.rows[URL] = SITE_RESULT
    assert asyncio.run(merge(SEARCH, "1", ports, crawl_failed=True)).crawl_status == "error"
    assert asyncio.run(merge(SEARCH, "2", ports)).crawl_status is None and stored(ports, "2").crawl_status is None
    assert asyncio.run(merge(SEARCH, "missing", ports)).crawl_status is None


# Enrich


def test_enrich_checks_mx_and_verifies_each_address_once(tmp_path):
    verifier = FakeVerifier({"info@smile.com.au": "ok"})
    cache = MemoryVerifications()
    search = SEARCH.model_copy(update={"verify": True})
    branch = dataset_lead("2", emails=[*dataset_lead().emails, Contact(value="north@smile.com.au")])

    async def run():
        ports = make_ports(tmp_path, emails=EmailChecker(verifier, cache, retry_delay=0))
        await ports.leads.add(search.id, [dataset_lead(), branch, dataset_lead("3", emails=[])])
        return ports, await asyncio.gather(*(enrich(search, lead_id, ports) for lead_id in ("1", "2", "3", "1")))

    ports, outcomes = asyncio.run(run())
    # One address shared by two leads, and a stage run twice: the verifier is asked once for each address.
    assert sorted(verifier.asked) == ["info@smile.com.au", "north@smile.com.au"]
    assert [outcome.verification for outcome in outcomes] == [
        {"info@smile.com.au": "verifier"},
        {"info@smile.com.au": "verifier", "north@smile.com.au": "verifier"},
        {},
        {"info@smile.com.au": "verifier"},
    ]
    assert [(e.value, e.mx, e.verification) for e in stored(ports, "2", search).emails] == [
        ("info@smile.com.au", True, "ok"), ("north@smile.com.au", True, "invalid"),
    ]  # fmt: skip
    assert cache.rows == {"info@smile.com.au": "ok", "north@smile.com.au": "invalid"}

    tally = Tally()
    for outcome in outcomes:
        tally.enriched(outcome)
    assert (tally.verified("verifier"), tally.verified("cache"), tally.verified("failed")) == (2, 0, 0)

    # A later search finds both answers cached and asks nothing.
    async def later():
        ports = make_ports(tmp_path, emails=EmailChecker(verifier, cache, retry_delay=0))
        await ports.leads.add(search.id, [branch])
        return await enrich(search, "2", ports)

    assert set(asyncio.run(later()).verification.values()) == {"cache"} and len(verifier.asked) == 2


def test_enrich_stops_asking_once_the_verifier_refuses(tmp_path):
    class Refusing(FakeVerifier):
        async def verify(self, email):
            self.asked.append(email)
            raise VerifierRejected("insufficient credits")

    verifier = Refusing({})
    search = SEARCH.model_copy(update={"only_verified": True, "crawl": False})

    async def run():
        ports = make_ports(tmp_path, emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0))
        await ports.leads.add(search.id, [dataset_lead(), dataset_lead("2", emails=[Contact(value="b@smile.com.au")])])
        return ports, [await enrich(search, lead_id, ports) for lead_id in ("1", "2")]

    ports, outcomes = asyncio.run(run())
    assert verifier.asked == ["info@smile.com.au"] and ports.emails.rejected == ["insufficient credits"]
    assert [list(outcome.verification.values()) for outcome in outcomes] == [["failed"], ["failed"]]
    # No crawl, so no MX check either: it runs only as part of the crawl.
    assert [(e.mx, e.verification) for e in stored(ports, "2", search).emails] == [(None, "unknown")]


# Score, opener, finalize


class FakeModel:
    def __init__(self, scores):
        self.scores, self.scored, self.drafted = scores, [], []

    async def score(self, leads, icp, client=None, offer=None):
        self.scored += [lead.id for lead in leads]
        scored = [lead.model_copy(update={"icp_score": self.scores.get(lead.id), "icp_reasons": ["site"]}) for lead in leads]
        return scored, AIUsage(done=sum(1 for lead in scored if lead.icp_score is not None))

    async def outreach(self, leads, icp, offer=None, tone="", threshold=60, client=None):
        wanted = [lead for lead in leads if (lead.icp_score or 0) >= threshold]
        self.drafted += [lead.id for lead in wanted]
        drafted = [lead.model_copy(update={"outreach_angle": offer, "outreach_opener": f"Hi {lead.name}"}) for lead in wanted]
        return drafted or leads, AIUsage(done=len(wanted))

    def steps(self) -> AiSteps:
        return AiSteps(client=None, score=self.score, outreach=self.outreach)


def test_score_and_opener_write_once_and_are_not_paid_for_twice(tmp_path):
    model = FakeModel({"1": 90, "2": 40})
    search = SEARCH.model_copy(update={"icp": "implant clinics", "offer": "a booking tool"})
    ports = with_leads(tmp_path, dataset_lead(), dataset_lead("2"), dataset_lead("3"), ai=model.steps())
    tally = Tally()

    for _ in range(2):
        for lead_id in ("1", "2", "3"):
            tally.scored_lead(asyncio.run(score(search, lead_id, ports)))
        for lead_id in ("1", "2", "3"):
            tally.drafted(asyncio.run(opener(search, lead_id, ports)))

    assert [stored(ports, lead_id).icp_score for lead_id in ("1", "2", "3")] == [90, 40, None]
    assert (stored(ports).outreach_opener, stored(ports).outreach_angle) == ("Hi Smile Dental", "a booking tool")
    assert stored(ports, "2").outreach_opener is None
    # Only the lead the model could not score is tried again; a drafted opener is never redrafted.
    assert model.scored == ["1", "2", "3", "3"] and model.drafted == ["1"]
    assert (tally.scored, tally.openers) == (2, 1)


def test_score_judges_the_lead_as_only_verified_will_deliver_it(tmp_path):
    seen = []

    async def spy(leads, icp, client=None):
        seen.extend(leads)
        return leads, AIUsage()

    unverified = dataset_lead(emails=[Contact(value="info@smile.com.au", verification="invalid")])
    ports = with_leads(tmp_path, unverified, ai=AiSteps(client=None, score=spy, outreach=spy))
    asyncio.run(score(SEARCH.model_copy(update={"icp": "x", "only_verified": True}), "1", ports))
    assert seen[0].emails == [] and stored(ports).emails == unverified.emails


def test_finalize_filters_orders_and_summarises_and_can_run_twice(tmp_path):
    accepted = Contact(value="info@smile.com.au", verification="ok")
    refused = Contact(value="old@smile.com.au", verification="invalid")
    leads = [
        dataset_lead("1", emails=[accepted, refused], icp_score=40),
        dataset_lead("2", emails=[refused]),
        dataset_lead("3", emails=[], icp_score=90),
    ]
    search = SEARCH.model_copy(update={"icp": "implant clinics", "only_verified": True})
    ports = with_leads(tmp_path, *leads)
    the_plan = asyncio.run(plan(search, ports))
    tally = Tally(found=7, crawl_statuses={"ok": 3}, scored=2, ai_cost_usd=0.00123456,
                  verification={"info@smile.com.au": "verifier", "old@smile.com.au": "cache"})  # fmt: skip

    first = asyncio.run(finalize(search, the_plan, tally, ports))
    again = asyncio.run(finalize(search, the_plan, tally, ports))

    assert first == again
    assert [lead.id for lead in first.leads] == ["3", "1", "2"] == [lead.id for lead in asyncio.run(ports.leads.list(search.id))]
    assert [[email.value for email in lead.emails] for lead in first.leads] == [[], ["info@smile.com.au"], []]
    assert stored(ports, "2", search).emails == []
    assert (first.found, first.scored, first.ai_cost_usd, first.crawl_statuses) == (7, 2, 0.0012, {"ok": 3})
    assert (first.verified, first.verified_cached, first.verify_failed) == (1, 1, 0)
    finished = ports.events.events[-1]
    assert (finished.type, finished.status) == ("search.finished", "done")
    assert finished.summary == {"found": 7, "leads": 3, "with_website": 3, "with_phone": 3, "with_email": 1}


# The local runner


def test_local_runner_calls_the_stages_in_order_and_reports_typed_events(home):
    async def crawl_site(url, fetcher, robots, delay):
        if "baydental" in url:
            raise ValueError("odd response")
        return SiteResult(url=url, status="ok", emails=[Found(value="hello@smile.com.au", page=url, method="mailto")])

    verifier = FakeVerifier({"info@smile.com.au": "ok", "hello@smile.com.au": "ok"})
    parts = Parts(crawl_site=crawl_site, check_mx=mx_is_fine, crawl_delay=0, make_verifier=lambda: verifier)
    search = Search(category="dentist", region="-33.8688,151.2093", radius_km=5, verify=True)
    lines, seen = [], []

    result = run_local(search, home, lines.append, seen.append, parts)

    assert [event.type for event in seen] == [
        "search.started", "plan.region", "stage.started", "plan.categories", "plan.sources", "discover.completed",
        "stage.started", "stage.started", "stage.started", "stage.completed", "rules.applied", "search.finished",
    ]  # fmt: skip
    assert [event.stage for event in seen if event.type == "stage.started"] == ["download", "crawl", "enrich", "verify"]
    crawling, verifying = seen[6], seen[8]
    assert (crawling.total, crawling.cached) == (2, 0) and (verifying.total, verifying.cached) == (3, 0)
    assert lines[3:] == [
        "Crawling 2 websites (0 already cached)...",
        "Checking email domains...",
        "Verifying 3 email addresses (0 already verified)...",
        "Verified 3 addresses, 0 more from cache",
        "Left out 1 personal emails (opt-in)",
    ]

    smile, harbour, bay = result.leads
    assert [(e.value, e.source, e.mx, e.verification) for e in smile.emails] == [
        ("info@smile.com.au", "overture", True, "ok"), ("hello@smile.com.au", "crawl", True, "ok"),
    ]  # fmt: skip
    assert (smile.crawl_status, harbour.crawl_status, bay.crawl_status) == ("ok", None, "error")
    assert result.crawl_statuses == {"ok": 1, "error": 1} and result.verified == 3

    # The failed site was not cached, so only it is crawled again; every answer now comes from the cache.
    seen.clear()
    again = run_local(search, home, on_event=seen.append, parts=parts)
    crawling = next(event for event in seen if event.type == "stage.started" and event.stage == "crawl")
    assert (crawling.total, crawling.cached) == (1, 1)
    assert (again.verified, again.verified_cached) == (0, 3) and len(verifier.asked) == 3
    # A cached answer names no verifier: `verified_by` says who answered in this run.
    assert [e.verified_by for e in smile.emails] == ["fake", "fake"]
    unnamed = [lead.model_copy(update={"emails": [e.model_copy(update={"verified_by": None}) for e in lead.emails]})
               for lead in result.leads]  # fmt: skip
    assert again.leads == unnamed
