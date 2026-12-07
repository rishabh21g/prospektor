"""The website stage without a database: providers, the candidate filter, the match, the cache and
the graph. Nothing here touches the network."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from test_ai import FakeClient, api_error
from test_stages import dataset_lead

from prospektor.core.models import Contact
from prospektor.core.ratelimit import MemoryRateLimiter
from prospektor.pipeline.models import Search
from prospektor.pipeline.ports import AiSteps
from prospektor.pipeline.stages.website import cache_key, find_website, query_for
from prospektor.storage.protocol import TaskKey, queue_for
from prospektor.storage.redis import MemoryCoordination
from prospektor.tasks.limits import circuit_key
from prospektor.websearch import settings as website_settings
from prospektor.websearch.brave import BRAVE_KEY_HEADER, BRAVE_URL, BraveSearch
from prospektor.websearch.candidates import business_sites
from prospektor.websearch.match import accept_pick, decide
from prospektor.websearch.provider import Candidate, ProviderRefused, ProviderUnavailable, Query
from prospektor.websearch.serper import SERPER_KEY_HEADER_UNVERIFIED, SERPER_URL_UNVERIFIED, Serper
from prospektor.workers import dispatch, graph
from prospektor.workers import website as worker
from prospektor.workers.graph import LeadFacts
from prospektor.workers.runtime import MemoryProgress, Runtime
from prospektor.workers.stage import Defer

KEY = "sk-secret-key"
SEARCH = Search(id="srch_1", category="dentist", region="Sydney")
QUERY = Query(text="Smile Dental Sydney", country="AU")
OWN = {"link": "https://www.smiledental.com.au/contact", "title": "Smile Dental | Dentist in Sydney", "snippet": "Call (02) 5550 9094."}
YELP = {"link": "https://www.yelp.com.au/biz/smile-dental-sydney", "title": "Smile Dental - Sydney", "snippet": "02 5550 9094"}
PAGES = {"link": "https://www.yellowpages.com.au/nsw/sydney/smile-dental-1", "title": "Smile Dental Sydney", "snippet": "02 5550 9094"}


def no_site(**fields):
    """Smile Dental of Sydney as a place source describes it with no website."""
    return dataset_lead(**{"website": None, "domain": None, "emails": []} | fields)


def site(url: str, title: str = "", snippet: str = "") -> Candidate:
    return Candidate(url=url, title=title, snippet=snippet)


def serper_answering(*organic, status=200, panel=None):
    """An httpx client that answers as Serper does, and the requests it was sent."""
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        body = {"organic": list(organic)} | ({"knowledgeGraph": panel} if panel else {})
        return httpx.Response(status, json=body)

    return httpx.AsyncClient(transport=httpx.MockTransport(answer)), seen


class MemoryLookups:
    def __init__(self):
        self.rows = {}

    async def get(self, key):
        return self.rows.get(key)

    async def put(self, key, lookup):
        self.rows[key] = lookup


def asking(provider, http):
    async def search(query):
        return provider.name, await provider.search(query, http)

    return search


def never(*_):
    raise AssertionError("must not be asked")


def find(lead, http, cache=None, pick=None):
    cache = cache if cache is not None else MemoryLookups()
    return asyncio.run(find_website(lead, search=asking(Serper(KEY), http), cache=cache, pick=pick))


# The provider clients


def test_serper_is_asked_with_the_key_in_a_header_and_its_results_come_back_in_order():
    http, seen = serper_answering(OWN, YELP, panel={"title": "Smile Dental", "website": "https://smiledental.com.au"})
    found = asyncio.run(Serper(KEY).search(QUERY, http))

    [request] = seen
    assert (request.method, str(request.url)) == ("POST", SERPER_URL_UNVERIFIED)
    assert request.headers[SERPER_KEY_HEADER_UNVERIFIED] == KEY
    assert json.loads(request.content) == {"q": "Smile Dental Sydney", "gl": "au", "num": 10}
    assert [result.url for result in found] == ["https://smiledental.com.au", OWN["link"], YELP["link"]]
    assert found[1].snippet == OWN["snippet"]


@pytest.mark.parametrize(("status", "error"), [(401, ProviderRefused), (403, ProviderRefused), (429, ProviderUnavailable), (500, ProviderUnavailable)])
def test_a_refused_key_and_a_failing_provider_are_told_apart_and_neither_error_shows_the_key(status, error):
    http, _ = serper_answering(status=status)
    with pytest.raises(error) as raised:
        asyncio.run(Serper(KEY).search(QUERY, http))
    assert KEY not in str(raised.value)


def test_a_provider_that_cannot_be_reached_or_read_is_unavailable():
    def refuse(request):
        raise httpx.ConnectError("no route")

    unreachable = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    garbled = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, text="<html>")))
    for http in (unreachable, garbled):
        with pytest.raises(ProviderUnavailable):
            asyncio.run(Serper(KEY).search(QUERY, http))


def test_brave_is_asked_as_its_documentation_says():
    seen = []

    def answer(request):
        seen.append(request)
        results = [{"url": OWN["link"], "title": OWN["title"], "description": OWN["snippet"]}, {"title": "no link"}]
        return httpx.Response(200, json={"web": {"results": results}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    found = asyncio.run(BraveSearch(KEY).search(QUERY, http))

    [request] = seen
    assert request.method == "GET" and str(request.url).startswith(BRAVE_URL + "?")
    assert dict(request.url.params) == {"q": "Smile Dental Sydney", "count": "10", "country": "AU"}
    assert request.headers[BRAVE_KEY_HEADER] == KEY
    assert found == [site(OWN["link"], OWN["title"], OWN["snippet"])]


# The switch


@pytest.fixture
def clean_env(monkeypatch):
    names = ("WEBSITE_SEARCH", "SERPER_API_KEY", "BRAVE_API_KEY", "BRAVE_STORAGE_RIGHTS", "WEBSITE_SEARCH_MAX_PER_SEARCH")
    for name in names:
        monkeypatch.delenv(f"PROSPEKTOR_{name}", raising=False)
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_the_stage_is_off_until_the_switch_and_a_key_are_both_set(clean_env):
    assert website_settings.providers() == [] and website_settings.lookups_per_search() == 0
    clean_env.setenv("PROSPEKTOR_SERPER_API_KEY", KEY)
    assert website_settings.providers() == [] and website_settings.lookups_per_search() == 0
    clean_env.setenv("PROSPEKTOR_WEBSITE_SEARCH", "1")
    assert [provider.name for provider in website_settings.providers()] == ["serper"]
    assert website_settings.lookups_per_search() == 100
    clean_env.delenv("PROSPEKTOR_SERPER_API_KEY")
    assert website_settings.lookups_per_search() == 0
    clean_env.setenv("SERPER_API_KEY", KEY)  # the unprefixed fallback
    assert [provider.name for provider in website_settings.providers()] == ["serper"]


def test_brave_is_never_used_on_its_key_alone_because_its_terms_forbid_storing_a_result(clean_env):
    clean_env.setenv("PROSPEKTOR_WEBSITE_SEARCH", "1")
    clean_env.setenv("PROSPEKTOR_BRAVE_API_KEY", KEY)
    assert website_settings.providers() == [] and website_settings.lookups_per_search() == 0
    clean_env.setenv("PROSPEKTOR_BRAVE_STORAGE_RIGHTS", "true")
    clean_env.setenv("PROSPEKTOR_SERPER_API_KEY", KEY)
    assert [provider.name for provider in website_settings.providers()] == ["serper", "brave_search"]


# The candidate filter


def test_directories_social_networks_and_marketplaces_are_not_candidates():
    found = [
        site("https://www.yelp.com/biz/smile-dental"), site("https://www.yelp.co.uk/biz/smile-dental"),
        site("https://www.facebook.com/smiledental"), site("https://www.yellowpages.com.au/nsw/smile-dental"),
        site("https://www.tripadvisor.com/smile"), site("https://smile-dental.business.site/"),
        site("https://www.healthengine.com.au/dentist/smile"), site("https://en.wikipedia.org/wiki/Smile"),
        site("https://find-and-update.company-information.service.gov.uk/company/1"), site("https://www.amazon.com/smile"),
    ]  # fmt: skip
    assert business_sites(found) == []


def test_a_candidate_is_the_home_url_of_its_site_once_per_domain_and_only_over_http():
    found = [
        site("https://www.SmileDental.com.au/contact?x=1", "Smile " * 60, "s" * 900),
        site("https://book.smiledental.com.au/"), site("ftp://files.example.com/"), site("javascript:alert(1)"),
        site("http://203.0.113.9/"), site("https://user:pw@evil.example.com/"), site("not a url"),
        site("http://parkdental.com/about"),
    ]  # fmt: skip
    kept = business_sites(found)
    assert [candidate.url for candidate in kept] == ["https://www.smiledental.com.au/", "http://parkdental.com/"]
    assert len(kept[0].title) == 150 and len(kept[0].snippet) == 300
    assert len(business_sites([site(f"https://site{n}.com/") for n in range(30)], limit=3)) == 3


# The match


def test_a_domain_spelled_by_the_name_with_the_place_or_the_phone_beside_it_is_the_website():
    by_place = decide(no_site(), [site("https://smiledental.com.au/", "Smile Dental | Dentist in Sydney")])
    assert (by_place.url, by_place.method, by_place.confidence) == ("https://smiledental.com.au/", "name", 0.85)
    by_phone = decide(no_site(), [site("https://smile-dental-sydney.com/", "Welcome", "Call us on (02) 5550 9094")])
    assert (by_phone.url, by_phone.method, by_phone.confidence) == ("https://smile-dental-sydney.com/", "phone", 0.95)


def test_a_name_match_with_nothing_of_the_place_is_not_accepted_by_rule():
    """Smile Dental of some other town owns smiledental.com: the rules do not take it."""
    decision = decide(no_site(), [site("https://smiledental.com/", "Smile Dental - Austin, Texas", "512 555 0100")])
    assert decision.url is None and [asked.url for asked in decision.ask] == ["https://smiledental.com/"]


def test_a_directory_page_is_never_accepted_even_when_it_shows_the_name_the_place_and_the_phone():
    listing = "Smile Dental, Sydney NSW 2000. Phone 02 5550 9094"
    unlisted = [
        site("https://dentalfinder.com.au/", "Smile Dental Sydney", listing),
        site("https://sydneydentists.directory/", "Smile Dental Sydney", listing),
        site("https://localbiz.com/", "Smile Dental Sydney", listing),
    ]
    decision = decide(no_site(), unlisted)
    assert (decision.url, decision.reason, decision.ask) == (None, "no_candidate", ())
    # And the ones the filter knows never reach the match at all.
    assert business_sites([Candidate(url=YELP["link"]), Candidate(url=PAGES["link"])]) == []


def test_two_plausible_candidates_give_no_match_and_the_model_is_not_asked():
    both = [
        site("https://smiledental.com.au/", "Smile Dental Sydney CBD"),
        site("https://smile-dental.com/", "Smile Dental | Sydney's family dentist"),
    ]
    decision = decide(no_site(), both)
    assert (decision.url, decision.reason, decision.ask) == (None, "ambiguous", ())
    by_phone = [site(candidate.url, candidate.title, "02 5550 9094") for candidate in both]
    assert decide(no_site(), by_phone).reason == "ambiguous"


def test_the_phone_singles_one_out_of_two_sites_of_the_same_name():
    both = [
        site("https://smiledental.com.au/", "Smile Dental Sydney"),
        site("https://smile-dental.com/", "Smile Dental Sydney", "Phone (02) 5550 9094"),
    ]
    assert decide(no_site(), both).url == "https://smile-dental.com/"


def test_half_a_name_or_a_category_word_in_a_domain_names_nobody():
    for url in ("https://smile.com/", "https://dental.com.au/", "https://smiledentalgroupholdings.com/"):
        assert decide(no_site(), [site(url, "Smile Dental Sydney", "02 5550 9094")]).url is None
    one_word = no_site(name="Dentalis")
    assert decide(one_word, [site("https://dentalis.com.au/", "Dentalis Sydney")]).method == "name"


def test_the_models_pick_is_taken_only_when_it_is_sure_and_names_a_candidate():
    asked = (site("https://smiledental.com/"), site("https://smileclinic.com/"))
    assert accept_pick(asked, 2, 0.9).url == "https://smileclinic.com/"
    assert accept_pick(asked, 2, 0.9).method == "model" and accept_pick(asked, 2, 0.9).confidence == 0.7
    for choice, confidence in ((0, 1.0), (3, 1.0), (1, 0.79)):
        assert accept_pick(asked, choice, confidence).reason == "model_declined"


# The stage


def test_a_business_that_already_has_a_website_is_never_looked_up():
    http, seen = serper_answering(OWN)
    for lead in (dataset_lead(), no_site(website="https://www.facebook.com/smiledental")):
        outcome = find(lead, http, pick=never)
        assert (outcome.website, outcome.reason, outcome.searched) == (None, "has_website", False)
    assert seen == []


def test_a_lead_known_through_the_orgs_own_key_or_by_a_category_word_alone_is_not_sent_to_the_provider():
    http, seen = serper_answering(OWN)
    assert find(no_site(source="google_places"), http).reason == "org_scoped"
    assert find(no_site(name="Dentist"), http).reason == "not_searchable"
    assert find(no_site(locality=None, postcode=None), http).reason == "not_searchable"
    assert seen == []


def test_the_query_is_the_name_and_the_place_and_never_the_phone():
    assert query_for(no_site()) == QUERY
    assert "5550" not in query_for(no_site()).text


def test_a_found_site_comes_back_with_its_provider_and_the_directories_beside_it_are_ignored():
    http, seen = serper_answering(YELP, PAGES, OWN)
    outcome = find(no_site(), http, pick=never)
    assert (outcome.website, outcome.domain) == ("https://www.smiledental.com.au/", "smiledental.com.au")
    assert (outcome.source, outcome.method, outcome.confidence) == ("serper", "phone", 0.95)
    assert outcome.searched and not outcome.asked_model and len(seen) == 1


def test_results_that_are_all_directories_give_no_website():
    http, _ = serper_answering(YELP, PAGES)
    outcome = find(no_site(), http, pick=never)
    assert (outcome.website, outcome.reason, outcome.searched) == (None, "no_candidate", True)


def test_a_redelivered_task_does_not_pay_the_provider_twice():
    http, seen = serper_answering(OWN)
    cache = MemoryLookups()
    first = find(no_site(), http, cache)
    again = find(no_site(), http, cache)
    assert len(seen) == 1 and (first.searched, again.searched) == (True, False)
    assert again.website == first.website == "https://www.smiledental.com.au/" and again.source == "serper"


def test_no_website_is_remembered_too():
    http, seen = serper_answering(YELP)
    cache = MemoryLookups()
    assert [find(no_site(), http, cache).reason for _ in range(2)] == ["no_candidate"] * 2
    assert len(seen) == 1


def test_the_model_is_asked_only_where_the_rules_cannot_decide_and_its_answer_is_kept():
    elsewhere = {"link": "https://smiledental.com/", "title": "Smile Dental", "snippet": "Gentle family dentistry."}
    http, seen = serper_answering(elsewhere)
    cache, picks = MemoryLookups(), []

    async def pick(lead, candidates):
        picks.append([candidate.url for candidate in candidates])
        return 1, 0.9

    first = find(no_site(), http, cache, pick)
    again = find(no_site(), http, cache, never)
    assert (first.website, first.method, first.asked_model) == ("https://smiledental.com/", "model", True)
    assert (again.website, again.method, again.asked_model) == ("https://smiledental.com/", "model", False)
    assert picks == [["https://smiledental.com/"]] and len(seen) == 1


def test_an_unsure_model_or_no_model_gives_no_website():
    elsewhere = {"link": "https://smiledental.com/", "title": "Smile Dental", "snippet": "Austin, Texas"}
    http, _ = serper_answering(elsewhere)

    async def unsure(lead, candidates):
        return 1, 0.5

    async def unavailable(lead, candidates):
        return None

    assert find(no_site(), http, pick=unsure).reason == "model_declined"
    assert find(no_site(), http, pick=unavailable).reason == "model_unavailable"
    assert find(no_site(), http, pick=None).reason == "model_unavailable"


def test_the_cache_key_is_the_business_not_its_spelling():
    assert cache_key(no_site()) == cache_key(no_site(name="  SMILE   dental ", phones=[]))
    assert cache_key(no_site()) != cache_key(no_site(locality="Parramatta"))


# The graph


def shape(tasks):
    return [(task.lead_id, task.stage) for task in tasks]


LEADS = [
    LeadFacts(lead_id="a", website="http://a.com/", domain="a.com"),
    LeadFacts(lead_id="b", searchable=True),
    LeadFacts(lead_id="c", searchable=True, has_emails=True),
    LeadFacts(lead_id="d"),  # a Facebook page, or known through the org's own key
]


def test_with_the_stage_off_resolve_gives_every_lead_what_it_gave_before():
    assert shape(graph.after_resolve(SEARCH, LEADS)) == [("a", "crawl"), ("c", "enrich")]
    assert graph.after_resolve(SEARCH, LEADS) == graph.after_resolve(SEARCH, LEADS, site_lookups=0)


def test_a_lead_with_no_website_is_looked_up_and_one_that_has_a_website_never_is():
    tasks = graph.after_resolve(SEARCH, LEADS, site_lookups=10)
    assert shape(tasks) == [("a", "crawl"), ("b", "website"), ("c", "website")]
    looked_up = tasks[1]
    assert looked_up.row()["queue"] == "enrich" == queue_for("website") and looked_up.row()["state"] == "pending"
    assert dispatch.task_name_for("website") == "lead.website"
    has_one = LeadFacts(lead_id="e", website="http://e.com/", domain="e.com", searchable=True)
    assert shape(graph.after_resolve(SEARCH, [has_one], site_lookups=10)) == [("e", "crawl")]


def test_the_lookups_of_a_search_are_capped_and_go_to_the_first_leads():
    assert shape(graph.after_resolve(SEARCH, LEADS, site_lookups=1)) == [("a", "crawl"), ("b", "website"), ("c", "enrich")]


def test_a_search_that_does_not_crawl_looks_nothing_up():
    assert graph.after_resolve(SEARCH.model_copy(update={"crawl": False}), LEADS, site_lookups=10) == []


def test_a_found_site_is_crawled_and_no_site_leaves_the_lead_where_it_was():
    [crawl] = graph.after_website(SEARCH, "b", has_emails=False, url="https://b.com/", domain="b.com")
    assert (crawl.stage, crawl.lead_id, crawl.row()["queue"]) == ("crawl", "b", "crawl")
    assert crawl.input == {"url": "https://b.com/", "domain": "b.com", "need_text": False}
    assert graph.after_website(SEARCH, "b", has_emails=False) == []
    assert shape(graph.after_website(SEARCH, "c", has_emails=True)) == [("c", "enrich")]
    scored = SEARCH.model_copy(update={"icp": "family dentists"})
    assert shape(graph.after_website(scored, "b", has_emails=False)) == [("b", "score")]


def test_a_lookup_that_failed_for_good_does_not_strand_the_lead():
    key = TaskKey(search_id="srch_1", lead_id="b", stage="website", org_id="org_1", queue="enrich")
    assert shape(graph.failure_successors(key)) == [("b", "merge")]


# The worker's seams


def context(http, *, attempts=1, ai=lambda: None):
    keys = MemoryCoordination()
    runtime = Runtime(
        sessions=None, keys=keys, progress=MemoryProgress(), scratch_store=None, places=None, check_mx=None,
        make_fetcher=None, gate=None, url_lock=None, limiter=MemoryRateLimiter(), source_http=lambda: http, ai=ai,
    )  # fmt: skip
    held = SimpleNamespace(attempts=attempts, max_attempts=3)
    return SimpleNamespace(runtime=runtime, held=held, search_id="srch_1", org_id="org_1"), keys


def two_providers(serper_status: int):
    asked = []

    def answer(request):
        asked.append(request.url.host)
        if request.url.host == "google.serper.dev":
            return httpx.Response(serper_status, json={})
        return httpx.Response(200, json={"web": {"results": [{"url": OWN["link"], "title": OWN["title"]}]}})

    return httpx.AsyncClient(transport=httpx.MockTransport(answer)), asked


def test_a_refused_key_opens_the_providers_circuit_and_the_next_provider_is_asked():
    http, asked = two_providers(401)
    ctx, keys = context(http)
    chain = [Serper(KEY), BraveSearch(KEY)]

    async def run():
        first = await worker._search(ctx, chain)(QUERY)
        second = await worker._search(ctx, chain)(QUERY)
        return first, second, await keys.get(circuit_key("serper"))

    first, second, flag = asyncio.run(run())
    assert first[0] == second[0] == "brave_search" and first[1][0].url == OWN["link"]
    assert flag and KEY not in flag
    # The second lookup did not call the refused provider at all.
    assert asked == ["google.serper.dev", "api.search.brave.com", "api.search.brave.com"]


def test_a_failing_provider_uses_the_tasks_attempts_and_then_the_lead_goes_on_without_a_website():
    http, _ = serper_answering(status=503)
    early, _ = context(http, attempts=1)
    with pytest.raises(ProviderUnavailable):
        asyncio.run(worker._search(early, [Serper(KEY)])(QUERY))
    last, _ = context(http, attempts=3)
    assert asyncio.run(worker._search(last, [Serper(KEY)])(QUERY)) is None


def test_an_empty_bucket_puts_the_task_back_without_asking_the_provider():
    class Unreadable:
        async def take(self, buckets):
            raise ConnectionError("redis is down")

    http, seen = serper_answering(OWN)
    ctx, _ = context(http)
    ctx.runtime.limiter = Unreadable()
    with pytest.raises(Defer) as deferred:
        asyncio.run(worker._search(ctx, [Serper(KEY)])(QUERY))
    assert deferred.value.delay > timedelta(0) and seen == []


def test_lookups_are_kept_per_organisation():
    keys = MemoryCoordination()
    http, _ = serper_answering(OWN)

    async def run():
        mine, theirs = worker.KeyedLookups(keys, "org_1"), worker.KeyedLookups(keys, "org_2")
        await find_website(no_site(), search=asking(Serper(KEY), http), cache=mine)
        key = cache_key(no_site())
        return await mine.get(key), await theirs.get(key)

    mine, theirs = asyncio.run(run())
    assert mine.provider == "serper" and [c.url for c in mine.candidates] == ["https://www.smiledental.com.au/"]
    assert theirs is None


def model_steps(reply):
    client = FakeClient(reply)
    return AiSteps(client=client, score=None, outreach=None), client


def test_the_model_is_reached_through_its_gate_and_sees_the_results_as_data():
    steps, client = model_steps(lambda prompt, nth: {"choice": 1, "confidence": 0.92, "reason": "same town"})
    ctx, _ = context(None, ai=lambda: steps)
    lead, asked = no_site(phones=[Contact(value="+61255509094")]), (site("https://smiledental.com/", "Smile Dental", "Sydney"),)

    async def run():
        pick = await worker._picker(ctx)
        return await pick(lead, asked)

    assert asyncio.run(run()) == (1, 0.92)
    [call] = client.calls
    prompt = call["messages"][0]["content"]
    assert "Name: Smile Dental" in prompt and "https://smiledental.com/" in prompt and "+61255509094" in prompt
    assert call["max_tokens"] <= 600 and "untrusted" in call["system"][0]["text"]


def test_no_model_key_or_a_refused_one_means_no_pick():
    ctx, _ = context(None)
    assert asyncio.run(worker._picker(ctx)) is None

    steps, _ = model_steps(lambda prompt, nth: api_error(401))
    refused, keys = context(None, ai=lambda: steps)

    async def run():
        pick = await worker._picker(refused)
        answer = await pick(no_site(), (site("https://smiledental.com/"),))
        return answer, await keys.get(circuit_key("anthropic")), await worker._picker(refused)

    answer, flag, afterwards = asyncio.run(run())
    assert answer is None and flag and afterwards is None
