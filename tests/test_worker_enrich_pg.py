"""Enrichment through the worker handlers, on a real Postgres: a refused provider ends a search
`partial`, and the email finder's addresses are stored, cached and charged.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. The finder and the verifier are fakes:
no provider client is built. Nothing here touches the network.
"""

import secrets
from datetime import UTC, datetime
from functools import partial

import httpx
import pytest
from test_ai import FakeClient, api_error
from test_enrich_waterfall import FakeFinder
from test_stages import FakePlaces
from test_workers import (  # noqa: F401  (fixtures: the engines, an org with credits, the in-memory queue)
    EVERYWHERE,
    GRANTED,
    HeldVerifier,
    business,
    businesses,
    engines,
    harness,
    in_memory_queue,
    org_id,
)

from prospektor.ai.icp import score_leads
from prospektor.ai.outreach import suggest_outreach
from prospektor.core.models import SiteResult
from prospektor.pipeline.models import Search
from prospektor.pipeline.ports import AiSteps, Finds
from prospektor.storage.caches import PgFinderCache
from prospektor.storage.leads import PgLeads
from prospektor.verify.provider import VerifierRejected

pytestmark = pytest.mark.asyncio

SCORED = {"score": 80, "reasons": ["offers implants"], "signals": {}}
OPENER = {"angle": "Implant bookings", "opener": "Hi, I saw you offer implants."}


def model(reply) -> tuple[AiSteps, FakeClient]:
    client = FakeClient(reply)
    return AiSteps(client=client, score=partial(score_leads, transient_fallback=False), outreach=suggest_outreach), client


async def site_without_an_email(url, fetcher, robots, delay):
    today = datetime.now(UTC).date().isoformat()
    return SiteResult(url=url, status="ok", fetched=today, text="We do implants.")


class DomainFinderFake(FakeFinder):
    """Knows one address for every domain it is asked about."""

    async def find(self, domain, ctx):
        self.known[domain] = [f"hello@{domain}"]
        return await super().find(domain, ctx)


def without_emails(count: int) -> list:
    tag = secrets.token_hex(3)
    return [business(number, tag, emails=[]) for number in range(count)]


async def test_scoring_and_openers_run_as_tasks_and_a_scored_lead_is_charged_once(engines, org_id):  # noqa: F811
    steps, client = model(lambda prompt, nth: OPENER if "<offer>" in prompt else SCORED)
    h = harness(engines, FakePlaces(businesses(4)), ai=lambda: steps)
    search_id = await h.run(org_id, Search(**EVERYWHERE, icp="implant clinics"))

    row = await h.search_row(search_id)
    assert (row.status, row.error_code, row.summary["scored"], row.summary["openers"]) == ("done", None, 4, 4)
    assert await h.stage_states(search_id, "score") == ["succeeded"] * 4 == await h.stage_states(search_id, "opener")
    assert {call["max_tokens"] for call in client.calls} == {600} and len(client.calls) == 8
    leads = await h.leads(org_id, search_id)
    assert all(lead.icp_score == 80 and lead.outreach_opener == OPENER["opener"] for lead in leads)
    models = await h.sql("SELECT DISTINCT ai_model FROM leads WHERE search_id = :s", s=search_id)
    assert [stored.ai_model for stored in models] == [client.calls[0]["model"]]
    assert await h.ledger(search_id) == [
        ("reserve", None, -GRANTED), ("adjust", None, GRANTED - 8), ("release", None, 8),
        ("settle", "lead", -4), ("settle", "scored_lead", -4),
    ]  # fmt: skip


async def test_a_refused_model_key_ends_the_search_partial_with_its_leads_and_no_score_is_charged(engines, org_id):  # noqa: F811
    steps, client = model(lambda prompt, nth: api_error(401))
    h = harness(engines, FakePlaces(businesses(6)), ai=lambda: steps)
    search_id = await h.run(org_id, Search(**EVERYWHERE, icp="implant clinics"))

    row = await h.search_row(search_id)
    assert (row.status, row.error_code, row.lead_count) == ("partial", "scoring_unavailable", 6)
    # Tasks already past the circuit check each meet the refusal; none is retried and none fails.
    assert 1 <= len(client.calls) <= 6 and await h.stage_states(search_id, "score") == ["succeeded"] * 6
    assert await h.stage_states(search_id, "opener") == []
    assert all(lead.icp_score is None for lead in await h.leads(org_id, search_id))
    assert await h.ledger(search_id) == [
        ("reserve", None, -GRANTED), ("adjust", None, GRANTED - 12), ("release", None, 12), ("settle", "lead", -6),
    ]  # fmt: skip
    assert await h.credits(org_id) == (GRANTED - 6, 0)


async def test_a_refused_verifier_ends_the_search_partial_and_charges_no_verified_email(engines, org_id):  # noqa: F811
    class Refusing(HeldVerifier):
        async def verify(self, email: str) -> str:
            self.asked.append(email)
            raise VerifierRejected("insufficient credits")

    verifier = Refusing()
    h = harness(engines, FakePlaces(businesses(5)), verifier=lambda: verifier)
    search_id = await h.run(org_id, Search(**EVERYWHERE, crawl=False, verify=True))

    row = await h.search_row(search_id)
    assert (row.status, row.error_code, row.lead_count) == ("partial", "verifier_unavailable", 5)
    assert 1 <= len(verifier.asked) <= 5
    assert await h.ledger(search_id) == [
        ("reserve", None, -GRANTED), ("adjust", None, GRANTED - 10), ("release", None, 10), ("settle", "lead", -5),
    ]  # fmt: skip
    events = await h.sql("SELECT count(*) AS n FROM search_events WHERE search_id = :s AND type = 'source.skipped'", s=search_id)
    assert events[0].n == 1


async def test_the_finder_s_addresses_are_stored_cached_and_charged_and_a_second_search_asks_no_provider(engines, org_id):  # noqa: F811
    verifier, finder = HeldVerifier(), DomainFinderFake({})
    places = FakePlaces(without_emails(3))
    h = harness(engines, places, verifier=lambda: verifier, finder=lambda: finder, crawl_site=site_without_an_email)
    search_id = await h.run(org_id, Search(**EVERYWHERE, find_emails=True, limit=3))

    row = await h.search_row(search_id)
    assert (row.status, row.summary["emails_found"], row.summary["find_skipped_budget"]) == ("done", 3, 0)
    assert row.summary["with_email"] == 3 and len(finder.asked) == 3 and len(verifier.asked) == 3
    for lead in await h.leads(org_id, search_id):
        host = httpx.URL(lead.website).host
        assert [(e.value, e.source, e.verification, e.mx) for e in lead.emails] == [(f"hello@{host}", "icypeas", "ok", True)]
    stored = await h.sql(
        "SELECT DISTINCT source, key_scope, method, email_kind FROM lead_contacts WHERE search_id = :s AND kind = 'email'",
        s=search_id,
    )
    assert [tuple(found) for found in stored] == [("icypeas", "platform", "finder", "generic")]
    # One credit a lead and one a found address; the check that guards a find is not a verified email.
    assert await h.ledger(search_id) == [
        ("reserve", None, -6), ("release", None, 6), ("settle", "lead", -3), ("settle", "found_email", -3),
    ]  # fmt: skip
    for domain in finder.asked:
        [cached] = await h.sql("SELECT provider, found, emails FROM email_finder_cache WHERE domain = :d", d=domain)
        assert (cached.provider, cached.found, cached.emails) == ("icypeas", True, [f"hello@{domain}"])

    again = await h.run(org_id, Search(**EVERYWHERE, find_emails=True, limit=3))
    assert len(finder.asked) == 3 and len(verifier.asked) == 3
    assert (await h.search_row(again)).summary["emails_found"] == 3
    assert ("settle", "found_email", -3) in await h.ledger(again)
    assert await h.credits(org_id) == (GRANTED - 12, 0)


async def test_a_search_that_did_not_ask_for_the_finder_never_reaches_it(engines, org_id):  # noqa: F811
    verifier, finder = HeldVerifier(), DomainFinderFake({})
    h = harness(engines, FakePlaces(without_emails(2)), verifier=lambda: verifier, finder=lambda: finder,
                crawl_site=site_without_an_email)  # fmt: skip
    search_id = await h.run(org_id, Search(**EVERYWHERE))
    assert finder.asked == [] and await h.stage_states(search_id, "enrich") == []
    assert (await h.search_row(search_id)).summary["with_email"] == 0


async def test_the_finder_cache_keeps_an_empty_answer_and_refuses_another_provider(engines):  # noqa: F811
    sessions, _, _ = engines
    domain = f"{secrets.token_hex(4)}.example.com"
    async with sessions() as session, session.begin():
        cache = PgFinderCache(session)
        assert await cache.get(domain, "icypeas") is None
        await cache.put(domain, "icypeas", Finds(emails=[], checked=datetime.now(UTC).date()))
        kept = await cache.get(domain, "icypeas")
        assert kept is not None and kept.emails == [] and kept.checked == datetime.now(UTC).date()
        with pytest.raises(ValueError):
            await cache.put(domain, "apollo", Finds(emails=["a@b.com"], checked=kept.checked))


async def test_found_addresses_are_appended_once_and_survive_a_later_merge(engines, org_id):  # noqa: F811
    h = harness(engines, FakePlaces(businesses(1)))
    search_id = await h.run(org_id, Search(**EVERYWHERE))
    [lead] = await h.leads(org_id, search_id)
    before = len(lead.emails)
    found = lead.emails[0].model_copy(update={"value": f"found@{lead.domain}", "source": "icypeas", "verification": "ok"})

    async with h.sessions() as session, session.begin():
        store = PgLeads(session, org_id)
        await store.add_emails(search_id, lead.id, [found])
        await store.add_emails(search_id, lead.id, [found])
        merged = await store.get(search_id, lead.id)
        await store.set_contacts(
            search_id, lead.id, phones=merged.phones, emails=merged.emails, crawl_status="ok", site_text=None
        )
    [after] = await h.leads(org_id, search_id)
    assert [(e.value, e.source, e.verification) for e in after.emails][before:] == [(found.value, "icypeas", "ok")]
    assert len(after.emails) == before + 1
