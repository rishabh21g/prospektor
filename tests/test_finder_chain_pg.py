"""The finder chain on a real Postgres: a second provider's addresses are stored under its own name,
cached per provider and charged once (migration 0012 lets `hunter` into the shared cache).

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. The finders and the verifier are fakes.
"""

import secrets
from datetime import UTC, datetime

import httpx
import pytest
from test_enrich_waterfall import FakeFinder
from test_stages import FakePlaces
from test_worker_enrich_pg import DomainFinderFake, site_without_an_email, without_emails
from test_workers import (  # noqa: F401  (fixtures: the engines, an org with credits, the in-memory queue)
    EVERYWHERE,
    HeldVerifier,
    engines,
    harness,
    in_memory_queue,
    org_id,
)

from prospektor.pipeline.chain import PATTERN_GUESS, PatternGuess
from prospektor.pipeline.models import Search
from prospektor.pipeline.ports import Finds
from prospektor.storage.caches import PgFinderCache

pytestmark = pytest.mark.asyncio


class KnowsNothing(FakeFinder):
    def __init__(self):
        super().__init__({})


class Hunter(DomainFinderFake):
    name = "hunter"


async def test_the_second_finder_s_addresses_are_stored_under_its_name_and_each_provider_is_cached(engines, org_id):  # noqa: F811
    verifier, first, second = HeldVerifier(), KnowsNothing(), Hunter({})
    h = harness(
        engines, FakePlaces(without_emails(2)), verifier=lambda: verifier,
        finder=lambda: (first, second), crawl_site=site_without_an_email,
    )  # fmt: skip
    search_id = await h.run(org_id, Search(**EVERYWHERE, find_emails=True, limit=2))

    row = await h.search_row(search_id)
    assert (row.status, row.summary["emails_found"]) == ("done", 2)
    assert len(first.asked) == len(second.asked) == 2
    for lead in await h.leads(org_id, search_id):
        host = httpx.URL(lead.website).host
        assert [(e.value, e.source, e.verification) for e in lead.emails] == [(f"hello@{host}", "hunter", "ok")]
    stored = await h.sql(
        "SELECT DISTINCT source, key_scope, method FROM lead_contacts WHERE search_id = :s AND kind = 'email'",
        s=search_id,
    )
    assert [tuple(found) for found in stored] == [("hunter", "platform", "finder")]
    for domain in second.asked:
        cached = await h.sql("SELECT provider, found FROM email_finder_cache WHERE domain = :d ORDER BY provider", d=domain)
        assert [tuple(entry) for entry in cached] == [("hunter", True), ("icypeas", False)]
    # One found address a lead, however many providers were asked for it.
    assert ("settle", "found_email", -2) in await h.ledger(search_id)

    await h.run(org_id, Search(**EVERYWHERE, find_emails=True, limit=2))
    assert len(first.asked) == len(second.asked) == 2


async def test_a_proven_guess_is_stored_as_a_guess_and_never_enters_the_shared_cache(engines, org_id):  # noqa: F811
    verifier = HeldVerifier()
    h = harness(
        engines, FakePlaces(without_emails(1)), verifier=lambda: verifier,
        finder=lambda: (PatternGuess(),), crawl_site=site_without_an_email,
    )  # fmt: skip
    search_id = await h.run(org_id, Search(**EVERYWHERE, find_emails=True, limit=1))

    stored = await h.sql(
        "SELECT value, source, key_scope, method, email_kind, verification FROM lead_contacts"
        " WHERE search_id = :s AND kind = 'email'",
        s=search_id,
    )
    [guess] = stored
    assert guess.value.startswith("info@") and tuple(guess)[1:] == (PATTERN_GUESS, "platform", "guess", "generic", "ok")
    domain = guess.value.partition("@")[2]
    assert await h.sql("SELECT 1 FROM email_finder_cache WHERE domain = :d", d=domain) == []


async def test_the_shared_cache_takes_both_platform_finders_and_no_one_else(engines):  # noqa: F811
    sessions, _, _ = engines
    domain = f"{secrets.token_hex(4)}.example.com"
    today = datetime.now(UTC).date()
    async with sessions() as session, session.begin():
        cache = PgFinderCache(session)
        await cache.put(domain, "hunter", Finds(emails=[f"info@{domain}"], checked=today))
        await cache.put(domain, "icypeas", Finds(emails=[], checked=today))
        assert (await cache.get(domain, "hunter")).emails == [f"info@{domain}"]
        assert (await cache.get(domain, "icypeas")).emails == []
        for other in ("apollo", PATTERN_GUESS):
            with pytest.raises(ValueError):
                await cache.put(domain, other, Finds(emails=["a@b.com"], checked=today))
