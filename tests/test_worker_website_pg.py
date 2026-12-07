"""The website stage through the worker handlers, on a real Postgres: a lead with no website gets
one from the search provider, is crawled and gets the site's email.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. The provider is an `httpx.MockTransport`.
Nothing here touches the network.
"""

import json
import secrets

import httpx
import pytest
from test_stages import FakePlaces
from test_workers import (  # noqa: F401  (fixtures: the engines, an org with credits, the in-memory queue)
    EVERYWHERE,
    business,
    engines,
    harness,
    in_memory_queue,
    org_id,
)

from prospektor import tasks
from prospektor.pipeline.models import Search
from prospektor.workers import website

pytestmark = pytest.mark.asyncio


class FakeSerper:
    """Answers every query with a directory page and the business's own site, named after it."""

    def __init__(self):
        self.queries: list[str] = []
        self.http = httpx.AsyncClient(transport=httpx.MockTransport(self._answer))

    def _answer(self, request: httpx.Request) -> httpx.Response:
        query = json.loads(request.content)["q"]
        self.queries.append(query)
        name, place = query.rsplit(" ", 1)
        label = "".join(name.lower().split())
        organic = [
            {"link": f"https://www.yelp.com/biz/{label}", "title": f"{name} - {place}", "snippet": "Reviews"},
            {"link": f"https://www.{label}.com.au/about", "title": f"{name} | {place}", "snippet": "Family dentist."},
        ]
        return httpx.Response(200, json={"organic": organic})


def without_sites(count: int) -> list:
    """Two-word names of letters only, so each spells a domain of its own."""
    tag = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz") for _ in range(6))
    return [
        business(n, tag, name=f"{tag}{'abcdefghij'[n]} Dental", locality="Sydney", website=None, domain=None, emails=[])
        for n in range(count)
    ]  # fmt: skip


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_WEBSITE_SEARCH", "1")
    monkeypatch.setenv("PROSPEKTOR_SERPER_API_KEY", "sk-test")
    monkeypatch.delenv("PROSPEKTOR_WEBSITE_SEARCH_MAX_PER_SEARCH", raising=False)


@pytest.fixture(autouse=True)
def website_handler(in_memory_queue):  # noqa: F811
    tasks.task("lead.website", queue="enrich")(website.find_lead_website)


def set_up(engines, leads):  # noqa: F811
    serper = FakeSerper()
    return harness(engines, FakePlaces(leads), source_http=lambda: serper.http), serper


async def test_a_lead_with_no_website_is_found_one_crawled_and_given_its_email(engines, org_id, switched_on):  # noqa: F811
    listed = business(9, secrets.token_hex(3))
    h, serper = set_up(engines, [*without_sites(2), listed])
    search_id = await h.run(org_id, Search(**EVERYWHERE))

    leads = {lead.name: lead for lead in await h.leads(org_id, search_id)}
    found = [lead for lead in leads.values() if lead.name != listed.name]
    assert len(serper.queries) == 2 and all(listed.name not in query for query in serper.queries)
    for lead in found:
        label = "".join(lead.name.lower().split())
        assert (lead.website, lead.domain, lead.crawl_status) == (f"https://www.{label}.com.au/", f"{label}.com.au", "ok")
        assert [email.value for email in lead.emails] == [f"hello@{label}.com.au"]
    assert leads[listed.name].website == listed.website
    assert await h.stage_states(search_id, "website") == ["succeeded"] * 2
    assert await h.stage_states(search_id, "crawl") == ["succeeded"] * 3
    rows = await h.sql(
        "SELECT c.source, c.method, c.key_scope, l.attributes->'website_match' AS matched, l.has_website "
        "FROM lead_contacts c JOIN leads l ON l.id = c.lead_id "
        "WHERE c.search_id = :s AND c.kind = 'website' AND c.source = 'serper'", s=search_id,
    )  # fmt: skip
    assert len(rows) == 2
    for row in rows:
        assert (row.source, row.method, row.key_scope, row.has_website) == ("serper", "name", "platform", True)
        assert (row.matched["source"], row.matched["method"], row.matched["confidence"]) == ("serper", "name", 0.85)
    row = await h.search_row(search_id)
    assert (row.status, row.summary["with_email"]) == ("done", 3)
    # A found website costs no credit: three leads, three credits.
    assert row.credits_spent == 3


async def test_with_the_stage_off_or_no_key_a_search_is_what_it_was(engines, org_id, monkeypatch):  # noqa: F811
    monkeypatch.delenv("PROSPEKTOR_WEBSITE_SEARCH", raising=False)
    monkeypatch.setenv("PROSPEKTOR_SERPER_API_KEY", "sk-test")
    h, serper = set_up(engines, without_sites(2))
    off = await h.run(org_id, Search(**EVERYWHERE))
    monkeypatch.setenv("PROSPEKTOR_WEBSITE_SEARCH", "1")
    monkeypatch.delenv("PROSPEKTOR_SERPER_API_KEY")
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    keyless = await h.run(org_id, Search(**EVERYWHERE))

    assert serper.queries == []
    for search_id in (off, keyless):
        assert await h.states(search_id) == {("", "plan"): "succeeded", ("", "resolve"): "succeeded", ("", "finalize"): "succeeded"}
        assert all(lead.website is None and not lead.emails for lead in await h.leads(org_id, search_id))


async def test_duplicate_messages_and_a_second_search_do_not_pay_the_provider_again(engines, org_id, switched_on):  # noqa: F811
    h, serper = set_up(engines, without_sites(3))
    h.duplicate = True
    first = await h.run(org_id, Search(**EVERYWHERE))
    assert len(serper.queries) == 3
    attempts = await h.sql("SELECT attempts, state FROM search_tasks WHERE search_id = :s AND stage = 'website'", s=first)
    assert [(row.attempts, row.state) for row in attempts] == [(1, "succeeded")] * 3

    # The same businesses again, for the same organisation: answered from the cache.
    second = await h.run(org_id, Search(**EVERYWHERE))
    assert len(serper.queries) == 3
    assert all(lead.website for lead in await h.leads(org_id, second))


async def test_a_task_that_dies_after_the_provider_answered_does_not_ask_it_again(engines, org_id, switched_on, monkeypatch):  # noqa: F811
    h, serper = set_up(engines, without_sites(1))
    real, died = website.graph.after_website, []

    def dies_once(*args, **kwargs):
        if not died:
            died.append(True)
            raise RuntimeError("the worker died before its commit")
        return real(*args, **kwargs)

    monkeypatch.setattr(website.graph, "after_website", dies_once)
    search_id = await h.run(org_id, Search(**EVERYWHERE))

    [task] = await h.sql("SELECT attempts, state FROM search_tasks WHERE search_id = :s AND stage = 'website'", s=search_id)
    assert (task.attempts, task.state) == (2, "succeeded") and len(serper.queries) == 1
    [lead] = await h.leads(org_id, search_id)
    assert lead.website and lead.emails
    contacts = await h.sql("SELECT count(*) AS n FROM lead_contacts WHERE search_id = :s AND kind = 'website'", s=search_id)
    assert contacts[0].n == 1


async def test_the_lookups_of_a_search_are_capped(engines, org_id, switched_on, monkeypatch):  # noqa: F811
    monkeypatch.setenv("PROSPEKTOR_WEBSITE_SEARCH_MAX_PER_SEARCH", "1")
    h, serper = set_up(engines, without_sites(3))
    search_id = await h.run(org_id, Search(**EVERYWHERE))
    assert len(serper.queries) == 1 and await h.stage_states(search_id, "website") == ["succeeded"]
    assert sum(1 for lead in await h.leads(org_id, search_id) if lead.website) == 1


async def test_a_provider_that_keeps_failing_leaves_the_search_done_and_the_lead_without_a_website(engines, org_id, switched_on):  # noqa: F811
    failing = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(503)))
    h = harness(engines, FakePlaces(without_sites(1)), source_http=lambda: failing)
    search_id = await h.run(org_id, Search(**EVERYWHERE))

    row = await h.search_row(search_id)
    [task] = await h.sql("SELECT attempts, state, result FROM search_tasks WHERE search_id = :s AND stage = 'website'", s=search_id)
    assert (row.status, task.state, task.attempts, task.result["reason"]) == ("done", "succeeded", 3, "search_unavailable")
    assert all(lead.website is None for lead in await h.leads(org_id, search_id))
