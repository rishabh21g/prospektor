"""The customer-key step of the email waterfall: the organisation's own
`enrich_place` providers, asked after the free steps for a lead with no address it can use.

Apollo is `apollo_fakes.FakeApollo`; the organisation's rows and the request counts are in memory.
`tests/test_customer_enrich_pg.py` runs the storage and the caps on Postgres.
"""

import asyncio

import httpx
import pytest
from apollo_fakes import (
    CONNECTION,
    DOMAIN,
    READY,
    FakeApollo,
    MemoryCaps,
    MemoryOrg,
    enricher,
    person,
)
from test_enrich_waterfall import FOUND, TODAY, FakeFinder, MemoryFinds, Pool, crawled
from test_pipeline import FakeVerifier
from test_stages import SEARCH, MemoryVerifications, dataset_lead, make_ports, stored

from prospektor.core.suppression import Suppression
from prospektor.pipeline import enriching
from prospektor.pipeline.finding import DomainFinder
from prospektor.pipeline.models import EnrichOutcome
from prospektor.pipeline.stages.customer_enrich import ordered
from prospektor.pipeline.stages.enrich import enrich
from prospektor.pipeline.verification import EmailChecker
from prospektor.sources.enablement import REASONS, OrgSourceState
from prospektor.sources.enrichment import Enrichment
from prospektor.sources.live.apollo import MATCH, ORGANIZATION, PEOPLE
from prospektor.storage import source_calls
from prospektor.workers import graph

NAMED = SEARCH.model_copy(update={"sources": ["apollo"]})
PERSONAL = NAMED.model_copy(update={"include_personal": True})
JANE = f"jane.smith@{DOMAIN}"


def with_people() -> FakeApollo:
    return FakeApollo(people={DOMAIN: [person()]})


def run(tmp_path, lead, search=NAMED, *, apollo=None, times=1, bound=None, **ports_fields):
    """One lead through `enrich` with Apollo bound. Returns the ports, the outcomes and the enricher."""
    apollo = apollo if apollo is not None else FakeApollo()
    bound = bound if bound is not None else enricher(apollo, search)

    async def go():
        ports = make_ports(tmp_path, enrichers=(bound,), **ports_fields)
        await ports.leads.add(search.id, [lead])
        return ports, [await enrich(search, lead.id, ports) for _ in range(times)]

    ports, outcomes = asyncio.run(go())
    return ports, outcomes, bound


def values(ports, search=NAMED):
    lead = stored(ports, "1", search)
    return [(c.value, c.source) for c in lead.phones], [(c.value, c.source, c.kind) for c in lead.emails]


# When it runs


def test_a_lead_with_no_address_gets_the_companys_phone_and_details_under_the_orgs_connection(tmp_path):
    apollo = FakeApollo()
    ports, [outcome], bound = run(tmp_path, crawled(), apollo=apollo)

    assert apollo.paths() == [ORGANIZATION]
    phones, emails = values(ports)
    assert ("+61290001111", "apollo") in phones and emails == []
    kept = ports.leads.enrichments[(NAMED.id, "1")]["apollo"]
    assert (kept["connection_id"], kept["record_id"]) == (CONNECTION, f"org-{DOMAIN}")
    assert kept["attributes"]["estimated_num_employees"] == 12
    assert outcome.source_values == {"apollo": 1} and outcome.source_stopped == {} and outcome.source_failed == []
    assert (bound.caps.reserved, bound.caps.returned, bound.caps.search) == ([1], [], 1)


def test_a_lead_that_already_has_an_address_it_can_use_is_never_sent(tmp_path):
    apollo = FakeApollo()
    ports, [outcome], bound = run(tmp_path, dataset_lead(crawl_status="ok"), apollo=apollo)
    # Nothing is read, reserved or opened for a lead the free steps satisfied.
    assert apollo.requests == [] and bound.org.opened == 0 and bound.caps.reserved == []
    assert outcome.source_values == {}


@pytest.mark.parametrize(
    ("why", "lead"),
    [("its site is on a shared host", crawled(domain=None)), ("it has no site", crawled(domain=None, website=None))],
)
def test_a_lead_without_a_domain_of_its_own_is_never_sent(tmp_path, why, lead):
    apollo = FakeApollo()
    run(tmp_path, lead, apollo=apollo)
    assert apollo.requests == [], why


def test_a_suppressed_site_is_never_sent(tmp_path):
    suppression = Suppression(tmp_path / "suppression")
    suppression.add(DOMAIN)
    apollo = FakeApollo()
    run(tmp_path, crawled(), apollo=apollo, suppression=suppression)
    assert apollo.requests == []


def test_a_search_that_names_no_enrichment_source_binds_none_and_asks_nobody(tmp_path):
    async def go():
        ports = make_ports(tmp_path)
        await ports.leads.add(SEARCH.id, [crawled()])
        return await enrich(SEARCH, "1", ports)

    assert asyncio.run(go()).source_values == {}


# No call without the organisation's enablement, connection and cap

NO_ROW = OrgSourceState()
OFF = OrgSourceState(enabled=False, connection_id=CONNECTION, connection_status="active", settings={"max_calls_per_search": 5})
NO_CONNECTION = OrgSourceState(enabled=True, settings={"max_calls_per_search": 5})
STALE = OrgSourceState(enabled=True, connection_id=CONNECTION, connection_status="needs_reauth", settings={"max_calls_per_search": 5})
NO_CAP = OrgSourceState(enabled=True, connection_id=CONNECTION, connection_status="active")
MONTH_ONLY = OrgSourceState(enabled=True, connection_id=CONNECTION, connection_status="active", settings={"max_calls_per_month": 100})
USD_ONLY = OrgSourceState(enabled=True, connection_id=CONNECTION, connection_status="active", settings={"max_usd_per_search": 5})


@pytest.mark.parametrize(
    ("state", "search", "available", "reason"),
    [
        (READY, NAMED, False, REASONS["unavailable"]),
        (NO_ROW, NAMED, True, REASONS["not_enabled"]),
        (OFF, NAMED, True, REASONS["not_enabled"]),
        (NO_CONNECTION, NAMED, True, REASONS["no_connection"]),
        (STALE, NAMED, True, REASONS["no_connection"]),
        (READY, SEARCH, True, REASONS["not_named"]),
        (NO_CAP, NAMED, True, REASONS["no_cap"]),
        (MONTH_ONLY, NAMED, True, REASONS["no_cap"]),
        (USD_ONLY, NAMED, True, enriching.NO_CALL_CAP),
    ],
)
def test_nothing_is_opened_or_sent_unless_the_org_enabled_it_holds_a_connection_and_set_a_cap(
    tmp_path, state, search, available, reason
):
    apollo = FakeApollo()
    bound = enricher(apollo, search, org=MemoryOrg(state_=state), available=available)
    ports, [outcome], _ = run(tmp_path, crawled(), search, apollo=apollo, bound=bound)

    assert apollo.requests == [] and bound.org.opened == 0 and bound.caps.reserved == []
    assert outcome.source_stopped == {"apollo": reason}
    assert values(ports, search) == ([("+61255509094", "overture")], [])


def test_the_searchs_own_budget_is_a_cap_and_can_only_lower_the_orgs(tmp_path):
    apollo = FakeApollo()
    lowered = NAMED.model_copy(update={"source_budgets": {"apollo": {"max_calls": 0}}})
    ports, [outcome], bound = run(tmp_path, crawled(), lowered, apollo=apollo)
    assert apollo.requests == [] and outcome.source_stopped == {"apollo": source_calls.SEARCH_CAP}

    alone = NAMED.model_copy(update={"source_budgets": {"apollo": {"max_calls": 3}}})
    bound = enricher(apollo, alone, org=MemoryOrg(state_=NO_CAP))
    run(tmp_path, crawled(), alone, apollo=apollo, bound=bound)
    assert apollo.paths() == [ORGANIZATION]


def test_a_credential_that_cannot_be_opened_stops_the_source_and_hands_the_reservation_back(tmp_path):
    apollo = FakeApollo()
    bound = enricher(apollo, NAMED, org=MemoryOrg(credential_=ValueError("sealed with a lost key")))
    _, [outcome], _ = run(tmp_path, crawled(), apollo=apollo, bound=bound)
    assert apollo.requests == [] and outcome.source_stopped == {"apollo": enriching.NO_CREDENTIAL}
    assert (bound.caps.search, bound.caps.month) == (0, 0)


# The caps


def test_the_monthly_cap_stops_it(tmp_path):
    apollo = FakeApollo()
    state = OrgSourceState(
        enabled=True, connection_id=CONNECTION, connection_status="active",
        settings={"max_calls_per_search": 50, "max_calls_per_month": 10},
    )  # fmt: skip
    # Nine made this month: one more fits.
    caps = MemoryCaps(month=9)
    bound = enricher(apollo, NAMED, org=MemoryOrg(state_=state), caps=caps)
    _, [outcome], _ = run(tmp_path, crawled(), apollo=apollo, bound=bound)
    assert apollo.paths() == [ORGANIZATION] and caps.month == 10 and outcome.source_stopped == {}

    # The month is used up: a refusal at the gate, before anything is opened.
    bound = enricher(apollo, NAMED, org=MemoryOrg(state_=state), caps=caps)
    _, [outcome], _ = run(tmp_path, crawled(), apollo=apollo, bound=bound)
    assert len(apollo.requests) == 1 and bound.org.opened == 0
    assert outcome.source_stopped == {"apollo": REASONS["month_cap"]}


def test_a_lead_that_would_cross_the_month_is_refused_whole(tmp_path):
    apollo = with_people()
    state = OrgSourceState(
        enabled=True, connection_id=CONNECTION, connection_status="active",
        settings={"max_calls_per_search": 50, "max_calls_per_month": 10},
    )  # fmt: skip
    caps = MemoryCaps(month=8)  # room for two; a lead with a person may take three
    bound = enricher(apollo, PERSONAL, org=MemoryOrg(state_=state), caps=caps)
    _, [outcome], _ = run(tmp_path, crawled(), PERSONAL, apollo=apollo, bound=bound)
    assert apollo.requests == [] and caps.month == 8
    assert outcome.source_stopped == {"apollo": source_calls.MONTH_CAP}


def test_the_search_cap_holds_however_many_leads_ask_at_once(tmp_path):
    apollo = FakeApollo()
    state = OrgSourceState(enabled=True, connection_id=CONNECTION, connection_status="active", settings={"max_calls_per_search": 3})
    caps = MemoryCaps()
    leads = [crawled(str(number)) for number in range(1, 9)]

    async def go():
        ports = make_ports(tmp_path)
        await ports.leads.add(NAMED.id, leads)
        tasks = []
        for lead in leads:
            # One enricher per task, as in the worker; the counts are the search's.
            mine = make_ports(tmp_path, leads=ports.leads, enrichers=(enricher(apollo, NAMED, org=MemoryOrg(state_=state), caps=caps),))
            tasks.append(enrich(NAMED, lead.id, mine))
        return await asyncio.gather(*tasks)

    outcomes = asyncio.run(go())
    assert len(apollo.requests) == 3 and caps.search == 3
    assert sum(1 for outcome in outcomes if outcome.source_stopped == {"apollo": source_calls.SEARCH_CAP}) == 5


def test_requests_a_lead_reserved_and_did_not_make_are_handed_back(tmp_path):
    apollo = FakeApollo(people={DOMAIN: []})  # Apollo lists nobody: the match is never asked
    _, _, bound = run(tmp_path, crawled(), PERSONAL, apollo=apollo)
    assert apollo.paths() == [ORGANIZATION, PEOPLE]
    assert (bound.caps.reserved, bound.caps.returned, bound.caps.search, bound.caps.month) == ([3], [1], 2, 2)


# People and the personal-email rule


def test_a_named_person_is_looked_up_only_for_a_search_that_keeps_personal_addresses(tmp_path):
    apollo = with_people()
    ports, _, _ = run(tmp_path, crawled(), NAMED, apollo=apollo)
    assert apollo.paths() == [ORGANIZATION] and values(ports)[1] == []

    apollo = with_people()
    ports, [outcome], _ = run(tmp_path, crawled(), PERSONAL, apollo=apollo)
    assert apollo.paths() == [ORGANIZATION, PEOPLE, MATCH]
    assert values(ports, PERSONAL)[1] == [(JANE, "apollo", "personal")]
    found = stored(ports, "1", PERSONAL).emails[0]
    assert (found.mx, found.verification) == (True, None)
    kept = ports.leads.enrichments[(PERSONAL.id, "1")]["apollo"]
    assert kept["attributes"]["person"] == {"name": "Jane Smith", "title": "Owner"}
    assert outcome.source_values == {"apollo": 2}


class Returning:
    """A provider that answers with fixed values, whatever the lead: the rules are the stage's to apply."""

    def __init__(self, name, *emails, kind="personal"):
        self.name, self.connection_id, self.stopped, self.asked = name, f"conn_{name}", None, 0
        self._emails, self._kind = emails, kind

    async def enrich(self, lead):
        from prospektor.sources.record import ContactValue

        self.asked += 1
        found = [ContactValue(value=e, source=self.name, fetched_at=TODAY, kind=self._kind) for e in self._emails]
        return Enrichment(record_id=f"{self.name}-1", emails=found)


def test_a_personal_address_is_not_stored_for_a_search_that_did_not_ask_for_them(tmp_path):
    ports, [outcome], _ = run(tmp_path, crawled(), NAMED, bound=Returning("apollo", JANE))
    assert values(ports)[1] == [] and outcome.source_values == {"apollo": 0}


def test_a_suppressed_address_is_neither_verified_nor_stored(tmp_path):
    suppression = Suppression(tmp_path / "suppression")
    suppression.add(JANE)
    verifier = FakeVerifier({JANE: "ok"})
    search = PERSONAL.model_copy(update={"verify": True})
    ports, _, _ = run(
        tmp_path, crawled(), search, bound=Returning("apollo", JANE), suppression=suppression,
        emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0),
    )  # fmt: skip
    assert verifier.asked == [] and values(ports, search)[1] == []


def test_an_address_from_the_orgs_provider_is_verified_on_the_platforms_key_when_the_search_asks(tmp_path):
    verifier, pool = FakeVerifier({JANE: "ok"}), Pool()
    search = PERSONAL.model_copy(update={"verify": True})
    ports, [outcome], _ = run(
        tmp_path, crawled(), search, apollo=with_people(), claim=pool.claim,
        emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0),
    )  # fmt: skip
    assert verifier.asked == [JANE] and stored(ports, "1", search).emails[0].verification == "ok"
    assert outcome.billable_emails == [JANE] and pool.claims == [("verified_email", 1)]


def test_without_credits_the_address_is_kept_unverified_and_not_charged(tmp_path):
    verifier, pool = FakeVerifier({JANE: "ok"}), Pool(credits=0)
    search = PERSONAL.model_copy(update={"verify": True})
    ports, [outcome], _ = run(
        tmp_path, crawled(), search, apollo=with_people(), claim=pool.claim,
        emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0),
    )  # fmt: skip
    assert verifier.asked == [] and outcome.billable_emails == [] and outcome.verify_skipped_budget == 1
    assert values(ports, search)[1] == [(JANE, "apollo", "personal")]


# Order, failure, repeats


def test_providers_are_asked_in_the_documented_order_until_one_satisfies_the_lead(tmp_path):
    first, second = Returning("apollo", kind="generic"), Returning("prospeo", f"hello@{DOMAIN}", kind="generic")
    assert [e.name for e in ordered((second, first))] == ["apollo", "prospeo"]

    async def go(enrichers):
        ports = make_ports(tmp_path, enrichers=enrichers)
        await ports.leads.add(NAMED.id, [crawled()])
        await enrich(NAMED, "1", ports)

    asyncio.run(go((second, first)))
    assert (first.asked, second.asked) == (1, 1)  # Apollo had no address, so the next was asked

    first, second = Returning("apollo", f"hello@{DOMAIN}", kind="generic"), Returning("prospeo", f"info@{DOMAIN}")
    asyncio.run(go((second, first)))
    assert (first.asked, second.asked) == (1, 0)


def test_the_platforms_finder_runs_only_when_the_orgs_provider_left_no_address(tmp_path):
    finding = PERSONAL.model_copy(update={"find_emails": True})

    def ports_fields(finder):
        verifier = FakeVerifier({FOUND: "ok", JANE: "ok"})
        return dict(
            emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0),
            finder=DomainFinder(finder, MemoryFinds(), ctx=None, today=lambda: TODAY),
        )

    finder = FakeFinder()
    run(tmp_path, crawled(), finding, apollo=with_people(), **ports_fields(finder))
    assert finder.asked == []

    finder = FakeFinder()
    ports, _, _ = run(tmp_path, crawled(), finding, apollo=FakeApollo(), **ports_fields(finder))
    assert finder.asked == [DOMAIN] and (FOUND, "icypeas", "generic") in values(ports, finding)[1]


@pytest.mark.parametrize("status", [429, 500, 400])
def test_a_provider_that_fails_never_fails_the_lead(tmp_path, status):
    apollo = FakeApollo(fail_next=[httpx.Response(status, json={"error": "no"})])
    finding = NAMED.model_copy(update={"find_emails": True})
    finder, verifier = FakeFinder(), FakeVerifier({FOUND: "ok"})
    ports, [outcome], bound = run(
        tmp_path, crawled(), finding, apollo=apollo,
        emails=EmailChecker(verifier, MemoryVerifications(), retry_delay=0),
        finder=DomainFinder(finder, MemoryFinds(), ctx=None, today=lambda: TODAY),
    )  # fmt: skip
    assert outcome.source_failed == ["apollo"] and outcome.source_stopped == {}
    # The request was made, so it stays counted; the waterfall goes on to the next step.
    assert bound.caps.search == 1 and finder.asked == [DOMAIN] and outcome.found_emails == [FOUND]


def test_a_refused_connection_stops_the_source_for_the_search_and_the_lead_goes_on(tmp_path):
    apollo = FakeApollo(fail_next=[httpx.Response(401, json={"error": "expired"})])
    ports, [first, second], bound = run(tmp_path, crawled(), apollo=apollo, times=2)
    assert first.source_stopped == {"apollo": enriching.REJECTED} and bound.org.flagged == 1
    # The same task's enricher answers nothing more.
    assert len(apollo.requests) == 1 and second.source_values == {}


def test_a_source_an_earlier_task_stopped_is_not_asked_and_not_reported_again(tmp_path):
    apollo = FakeApollo()

    async def off() -> bool:
        return True

    bound = enricher(apollo, NAMED, switched_off=off)
    _, [outcome], _ = run(tmp_path, crawled(), apollo=apollo, bound=bound)
    assert apollo.requests == [] and outcome == EnrichOutcome()


def test_a_repeat_of_the_task_does_not_pay_for_a_lead_apollo_already_answered(tmp_path):
    apollo = FakeApollo()
    ports, outcomes, bound = run(tmp_path, crawled(), apollo=apollo, times=2)
    assert apollo.paths() == [ORGANIZATION] and bound.caps.reserved == [1]
    assert values(ports)[0].count(("+61290001111", "apollo")) == 1


def test_a_domain_apollo_does_not_know_writes_nothing(tmp_path):
    apollo = FakeApollo(organizations={})
    ports, [outcome], _ = run(tmp_path, crawled(), apollo=apollo)
    assert ports.leads.enrichments == {} and outcome.source_values == {}
    assert values(ports) == ([("+61255509094", "overture")], [])


# Nothing reaches a shared cache


def test_nothing_apollo_returned_reaches_a_shared_cache(tmp_path):
    finds, verifications = MemoryFinds(), MemoryVerifications()
    finding = PERSONAL.model_copy(update={"find_emails": True})
    ports, _, _ = run(
        tmp_path, crawled(), finding, apollo=with_people(),
        emails=EmailChecker(FakeVerifier({JANE: "ok"}), verifications, retry_delay=0),
        finder=DomainFinder(FakeFinder(), finds, ctx=None, today=lambda: TODAY),
    )  # fmt: skip
    assert values(ports, finding)[1] == [(JANE, "apollo", "personal")]
    # The finder's cache, the site cache and the verification cache hold nothing of it: the search did not ask to verify.
    assert finds.rows == {} and ports.sites.rows == {} and verifications.rows == {}


# The stage graph


def test_a_search_that_names_apollo_gives_every_lead_an_enrich_task():
    def stages(search, **facts):
        return [task.stage for task in graph.after_merge(search, "lead_1", **facts)]

    assert stages(NAMED, has_emails=False) == ["enrich"]
    assert stages(SEARCH, has_emails=False) == []
    uncrawled = NAMED.model_copy(update={"crawl": False})
    lead = graph.LeadFacts(lead_id="lead_1", website="http://smile.com.au/", domain=DOMAIN)
    assert [task.stage for task in graph.after_resolve(uncrawled, [lead])] == ["enrich"]


# The worker's handler: the org's rows, its shared connection and the event


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    def begin(self):
        return self


def handled(tmp_path, monkeypatch, lead, search, apollo, *, state=READY, held=None):
    """`lead.enrich` over in-memory ports with Apollo registered. Returns the context, the result and the counts."""
    from types import SimpleNamespace

    from test_worker_providers import context

    from prospektor.sources.live.apollo import ApolloConnector
    from prospektor.sources.registry import DISABLED_ENV, Registry
    from prospektor.workers import enrich as worker
    from prospektor.workers import place_enrich

    monkeypatch.delenv(DISABLED_ENV, raising=False)
    caps, opened = MemoryCaps(), []
    registry = Registry()
    registry.register(ApolloConnector())
    ctx = context(tmp_path, search, lead, stage="enrich")
    ctx.runtime.sources = registry
    ctx.runtime.source_http = apollo.client
    ctx.runtime.key_ring = lambda: "the ring"
    ctx.sessions = _Session

    async def org_state(session, org_id, source):
        return state

    async def month_calls(session, org_id, source):
        return caps.month

    async def reserve(session, org_id, search_id, source, calls, *, search_cap, month_cap):
        return await caps.reserve(calls, search_cap=search_cap, month_cap=month_cap)

    async def hand_back(session, org_id, search_id, source, calls):
        await caps.hand_back(calls)

    async def fresh(sessions, ring, provider, connection_id, now):
        opened.append((provider, connection_id))
        return None, held or SimpleNamespace(access_token="test-token-not-a-real-one", api_key=None)

    class Repo:
        def __init__(self, session, org_id):
            pass

        async def load(self, search_id):
            return search

    async def claim(ctx, metric, units):
        return True

    monkeypatch.setattr(worker, "SearchRepo", Repo)
    monkeypatch.setattr(worker, "_claim", claim)
    monkeypatch.setattr(place_enrich.org_sources, "state", org_state)
    monkeypatch.setattr(place_enrich.source_usage, "month_calls", month_calls)
    monkeypatch.setattr(place_enrich.source_calls, "reserve", reserve)
    monkeypatch.setattr(place_enrich.source_calls, "hand_back", hand_back)
    monkeypatch.setattr(place_enrich.connections, "fresh", fresh)
    monkeypatch.setattr(place_enrich, "integration_providers", lambda: {"apollo": "the apollo integration"})
    done = asyncio.run(worker._enrich(ctx))
    return ctx, done, caps, opened


def test_the_handler_asks_apollo_on_the_orgs_own_integration_connection_and_stores_the_answer(tmp_path, monkeypatch):
    apollo = FakeApollo()
    ctx, done, caps, opened = handled(tmp_path, monkeypatch, crawled(), NAMED, apollo)

    # The credential is the one the push uses: opened through the integration, as a bearer token.
    assert opened == [("the apollo integration", CONNECTION)]
    assert [(r["header"], r["sent"]) for r in apollo.requests] == [("Authorization", "Bearer test-token-not-a-real-one")]
    assert ("+61290001111", "apollo") in [(p.value, p.source) for p in ctx.lead().phones]
    assert done.result["source_values"] == {"apollo": 1} and caps.search == 1
    assert "source.skipped" not in [event.type for event in ctx.events]


def test_the_handler_says_once_why_the_source_stopped_and_later_tasks_do_not_ask(tmp_path, monkeypatch):
    apollo = FakeApollo()
    ctx, done, caps, opened = handled(tmp_path, monkeypatch, crawled(), NAMED, apollo, state=NO_CAP)
    assert apollo.requests == [] and opened == [] and caps.reserved == []
    skipped = [event for event in ctx.events if event.type == "source.skipped"]
    assert [(event.source, event.reason) for event in skipped] == [("apollo", REASONS["no_cap"])]
    assert done.result["source_stopped"] == {"apollo": REASONS["no_cap"]}

    # A second task of the same search reads the flag: no rows are read and nothing is said again.
    from prospektor.workers import enrich as worker

    again = asyncio.run(worker._enrich(ctx))
    assert again.result["source_stopped"] == {} and len([e for e in ctx.events if e.type == "source.skipped"]) == 1


def test_the_handler_binds_nothing_for_a_search_that_did_not_name_apollo(tmp_path, monkeypatch):
    apollo = FakeApollo()
    ctx, done, caps, opened = handled(tmp_path, monkeypatch, crawled(), SEARCH, apollo)
    assert apollo.requests == [] and opened == [] and done.result["source_values"] == {}
