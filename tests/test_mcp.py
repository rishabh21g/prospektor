import asyncio
import functools

import httpx
import pytest
from mcp import Client

from prospektor.ai.client import MissingAPIKey
from prospektor.core import pipeline
from prospektor.core.models import BBox, Contact, Lead, Region, SearchResult
from prospektor.core.suppression import Suppression
from prospektor.crawl.fetch import Fetcher
from prospektor.discovery.categories import UnknownCategory
from prospektor.discovery.geocode import RegionNotFound
from prospektor.interfaces import mcp_server
from prospektor.verify.provider import MissingVerifierKey

SYDNEY = Region(name="Sydney, NSW, Australia", lat=-33.87, lng=151.21, bbox=BBox(west=151, south=-34, east=152, north=-33))
LEADS = [
    Lead(
        id="1",
        name="Smile Dental",
        category="dental_clinic",
        address="1 George St",
        locality="Sydney",
        postcode="2000",
        region="NSW",
        country="AU",
        lat=-33.87,
        lng=151.21,
        website="http://smile.com.au",
        domain="smile.com.au",
        phones=[Contact(value="+61255509094", confirmed=True)],
        emails=[
            Contact(value="info@smile.com.au", source="crawl", page="http://smile.com.au/contact", kind="generic", mx=True)
        ],
        crawl_status="ok",
    ),
    Lead(id="2", name="Harbour Dental", lat=-33.86, lng=151.22, website="https://facebook.com/harbourdental"),
    Lead(id="3", name="No Contact Dental", lat=-33.86, lng=151.22),
]


@pytest.fixture
def calls(monkeypatch):
    """Replace the pipeline with a canned result and record how it was called."""
    seen = []

    def fake_find_leads(category, region, **options):
        seen.append({"category": category, "region": region, **options})
        options["on_status"]("Region: Sydney")
        leads = LEADS[: options.get("limit")]
        scoring = {}
        if options.get("icp"):
            scored = leads[0].model_copy(
                update={
                    "icp_score": 82,
                    "icp_reasons": ["Family practice", "No online booking"],
                    "outreach_angle": "Lead with online booking",
                    "outreach_opener": "Hi Smile Dental team.",
                }
            )
            leads = [scored, *leads[1:]]
            scoring = {"scored": 1, "openers": 1, "ai_failed": 1, "ai_cost_usd": 0.0042}
        if options.get("verify"):
            emails = [email.model_copy(update={"verification": "ok"}) for email in leads[0].emails]
            leads = [leads[0].model_copy(update={"emails": emails}), *leads[1:]]
            scoring |= {"verified": 1, "verified_cached": 2, "verify_failed": 0}
        return SearchResult(
            region=SYDNEY,
            categories=["dental_clinic"],
            found=4,
            leads=leads,
            crawl_statuses={"ok": 1} if options.get("crawl", True) else {},
            **scoring,
        )

    monkeypatch.setattr(pipeline, "find_leads", fake_find_leads)
    return seen


def fail_with(monkeypatch, error):
    def fake_find_leads(category, region, **options):
        raise error

    monkeypatch.setattr(pipeline, "find_leads", fake_find_leads)


def call(tool, arguments, progress=None):
    async def run():
        async with Client(mcp_server.mcp) as client:
            return await client.call_tool(tool, arguments, progress_callback=progress)

    return asyncio.run(run())


def test_lists_three_described_tools():
    async def run():
        async with Client(mcp_server.mcp) as client:
            return (await client.list_tools()).tools

    tools = {tool.name: tool for tool in asyncio.run(run())}
    assert set(tools) == {"search_leads", "estimate_leads", "enrich_site", "build_icp", "draft_email"}
    assert tools["search_leads"].input_schema["required"] == ["category", "region"]
    assert "ctx" not in tools["search_leads"].input_schema["properties"]
    assert all("legally responsible" in tool.description for name, tool in tools.items() if name not in ("estimate_leads", "build_icp"))


def test_search_leads_returns_summary_and_compact_leads(calls):
    result = call("search_leads", {"category": "dentist", "region": "Sydney NSW", "radius_km": 10})

    assert not result.is_error
    assert calls == [
        {"category": "dentist", "region": "Sydney NSW", "radius_km": 10, "limit": 50, "crawl": True, "on_status": calls[0]["on_status"]}
    ]
    summary = result.structured_content["summary"]
    assert summary["region"] == {"name": "Sydney, NSW, Australia"}
    assert summary["categories"] == ["dental_clinic"]
    assert (summary["matching_records"], summary["returned"]) == (4, 3)
    assert (summary["with_website"], summary["with_phone"], summary["with_email"]) == (2, 1, 1)
    assert summary["fill_rates"] == {"website": 0.67, "phone": 0.33, "email": 0.33}
    assert summary["crawl"]["outcomes"] == {"ok": 1}
    assert summary["crawl"]["with_deliverable_email"] == 1

    smile, harbour, bare = result.structured_content["leads"]
    assert smile == {
        "name": "Smile Dental",
        "category": "dental_clinic",
        "website": "http://smile.com.au",
        "phones": [{"value": "+61255509094", "source": "overture", "confirmed": True}],
        "emails": [
            {"value": "info@smile.com.au", "source": "crawl", "page": "http://smile.com.au/contact", "kind": "generic", "mx": True}
        ],
        "address": "1 George St, Sydney, NSW, 2000, AU",
        "crawl_status": "ok",
    }
    assert harbour == {"name": "Harbour Dental", "website": "https://facebook.com/harbourdental"}
    assert bare == {"name": "No Contact Dental"}


def test_search_leads_passes_limit_and_crawl_and_bounds_limit(calls):
    result = call("search_leads", {"category": "dentist", "region": "Sydney", "limit": 1, "crawl": False})
    assert (calls[0]["limit"], calls[0]["crawl"]) == (1, False)
    assert result.structured_content["summary"]["returned"] == 1
    assert "crawl" not in result.structured_content["summary"]

    too_many = call("search_leads", {"category": "dentist", "region": "Sydney", "limit": 5000})
    assert too_many.is_error
    assert len(calls) == 1


def test_search_leads_scores_against_an_icp(calls):
    arguments = {"category": "dentist", "region": "Sydney", "icp": "family practices", "offer": "booking software"}
    result = call("search_leads", arguments | {"tone": "warm", "score_threshold": 70})

    assert not result.is_error
    assert (calls[0]["icp"], calls[0]["offer"], calls[0]["tone"], calls[0]["score_threshold"]) == (
        "family practices", "booking software", "warm", 70,
    )  # fmt: skip
    assert result.structured_content["summary"]["scoring"] == {"scored": 1, "openers": 1, "failed": 1, "cost_usd": 0.0042}
    smile, harbour, _ = result.structured_content["leads"]
    assert (smile["score"], smile["reasons"]) == (82, ["Family practice", "No online booking"])
    assert (smile["angle"], smile["opener"]) == ("Lead with online booking", "Hi Smile Dental team.")
    assert not {"score", "reasons", "angle", "opener"} & harbour.keys()

    # Without an icp the tone and threshold defaults are not passed and nothing about scoring is returned.
    plain = call("search_leads", {"category": "dentist", "region": "Sydney", "offer": "booking software"})
    assert not {"icp", "offer", "tone", "score_threshold"} & calls[1].keys()
    assert "scoring" not in plain.structured_content["summary"]


def test_scoring_preconditions_are_tool_errors(monkeypatch):
    fail_with(monkeypatch, MissingAPIKey("ANTHROPIC_API_KEY is not set; ICP scoring and outreach suggestions need it."))
    result = call("search_leads", {"category": "dentist", "region": "Sydney", "icp": "family practices"})
    assert result.is_error and "ANTHROPIC_API_KEY is not set" in result.content[0].text

    fail_with(monkeypatch, ValueError("Scoring needs the website text, so it cannot be combined with --no-crawl"))
    result = call("search_leads", {"category": "dentist", "region": "Sydney", "icp": "family practices", "crawl": False})
    assert result.is_error and "Scoring needs the website text" in result.content[0].text
    assert call("search_leads", {"category": "dentist", "region": "Sydney", "score_threshold": 101}).is_error


def test_search_leads_verifies_emails(calls, monkeypatch):
    result = call("search_leads", {"category": "dentist", "region": "Sydney", "verify": True})
    assert (calls[0]["verify"], calls[0]["only_verified"]) == (True, False)
    assert result.structured_content["summary"]["verification"] == {
        "verified": 1, "from_cache": 2, "failed": 0, "with_verified_email": 1,
    }  # fmt: skip
    assert result.structured_content["leads"][0]["emails"][0]["verification"] == "ok"

    call("search_leads", {"category": "dentist", "region": "Sydney", "only_verified": True})
    assert (calls[1]["verify"], calls[1]["only_verified"]) == (True, True)

    plain = call("search_leads", {"category": "dentist", "region": "Sydney"})
    assert not {"verify", "only_verified"} & calls[2].keys()
    assert "verification" not in plain.structured_content["summary"]
    assert "verification" not in plain.structured_content["leads"][0]["emails"][0]

    fail_with(monkeypatch, MissingVerifierKey("Email verification needs a MillionVerifier API key. Set MILLIONVERIFIER_API_KEY and run again."))
    result = call("search_leads", {"category": "dentist", "region": "Sydney", "verify": True})
    assert result.is_error and "MILLIONVERIFIER_API_KEY" in result.content[0].text


def test_search_leads_reports_progress(calls):
    messages = []

    async def progress(progress, total, message):
        messages.append(message)

    call("search_leads", {"category": "dentist", "region": "Sydney"}, progress)
    assert messages == ["Region: Sydney"]


def test_estimate_leads_counts_without_crawling(calls):
    result = call("estimate_leads", {"category": "dentist", "region": "Sydney NSW"})

    assert (calls[0]["crawl"], calls[0]["radius_km"]) == (False, None)
    assert "limit" not in calls[0]
    assert result.structured_content == {
        "region": {"name": "Sydney, NSW, Australia"},
        "categories": ["dental_clinic"],
        "matching_records": 4,
        "businesses": 3,
        "with_website": 2,
        "with_phone": 1,
        "with_email": 1,
        "fill_rates": {"website": 0.67, "phone": 0.33, "email": 0.33},
        "crawlable_websites": 1,
    }


def test_unknown_category_is_a_tool_error_with_suggestions(monkeypatch):
    fail_with(monkeypatch, UnknownCategory("dentits", ["dentist", "dental_clinic"]))
    result = call("search_leads", {"category": "dentits", "region": "Sydney"})

    assert result.is_error
    assert "Did you mean: dentist, dental_clinic?" in result.content[0].text
    assert "Retry with one of the suggestions" in result.content[0].text


def test_unknown_region_is_a_tool_error(monkeypatch):
    fail_with(monkeypatch, RegionNotFound("Could not find region: 'Atlantis'"))
    result = call("estimate_leads", {"category": "dentist", "region": "Atlantis"})

    assert result.is_error
    assert "Could not find region: 'Atlantis'" in result.content[0].text
    assert "radius_km" in result.content[0].text


def test_missing_radius_and_network_failures_are_tool_errors(monkeypatch):
    fail_with(monkeypatch, ValueError("A radius is required when the region is given as 'lat,lng'"))
    result = call("estimate_leads", {"category": "dentist", "region": "-33.87,151.21"})
    assert result.is_error and "A radius is required" in result.content[0].text

    fail_with(monkeypatch, httpx.ConnectError("no route"))
    result = call("estimate_leads", {"category": "dentist", "region": "Sydney"})
    assert result.is_error and "Network error" in result.content[0].text


SITE = {
    "/robots.txt": (200, "User-agent: *\nDisallow: /private"),
    "/": (200, '<a href="/contact">Contact us</a><a href="tel:0255509094">Call</a>'),
    "/contact": (
        200,
        '<a href="mailto:reception@smile.com.au">Email</a><a href="mailto:jane.smith@smile.com.au">Jane</a>'
        '<a href="mailto:optout@smile.com.au">Old</a>',
    ),
}


@pytest.fixture
def site(monkeypatch, tmp_path):
    monkeypatch.setenv("PROSPEKTOR_HOME", str(tmp_path))
    def handler(request: httpx.Request) -> httpx.Response:
        status, body = SITE.get(request.url.path, (404, "not found"))
        return httpx.Response(status, text=body, headers={"content-type": "text/html"})

    def offline_fetcher():
        return Fetcher(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), impersonate=False, retry_delay=0)

    monkeypatch.setattr(mcp_server, "Fetcher", offline_fetcher)
    monkeypatch.setattr(mcp_server, "crawl_site", functools.partial(mcp_server.crawl_site, delay=0))


def test_enrich_site_returns_published_contacts(site):
    result = call("enrich_site", {"url": "smile.com.au", "country": "au"})

    assert result.structured_content == {
        "url": "http://smile.com.au",
        "status": "ok",
        "pages_read": 2,
        # jane.smith@ is left out as a personal address.
        "emails": [
            {"value": "reception@smile.com.au", "kind": "generic", "page": "http://smile.com.au/contact"},
            {"value": "optout@smile.com.au", "kind": "other", "page": "http://smile.com.au/contact"},
        ],
        "phones": [{"value": "+61255509094", "page": "http://smile.com.au"}],
    }


def test_enrich_site_honours_the_suppression_list(site, tmp_path):
    suppression = Suppression(tmp_path)
    suppression.add("optout@smile.com.au")
    result = call("enrich_site", {"url": "smile.com.au"})
    assert [email["value"] for email in result.structured_content["emails"]] == ["reception@smile.com.au"]

    suppression.add("smile.com.au")
    result = call("enrich_site", {"url": "smile.com.au"})
    assert result.is_error and "suppression list" in result.content[0].text


def test_enrich_site_reports_robots_refusal(site):
    result = call("enrich_site", {"url": "https://smile.com.au/private/team"})
    assert result.structured_content["status"] == "robots"
    assert result.structured_content["emails"] == []


def test_enrich_site_rejects_shared_hosts_and_other_schemes(site):
    assert "shared host" in call("enrich_site", {"url": "https://facebook.com/harbourdental"}).content[0].text
    assert call("enrich_site", {"url": "file:///etc/passwd"}).is_error
