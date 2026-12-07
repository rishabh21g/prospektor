"""The customer-key step on Postgres: the request counts under their caps, the tagged rows, the purge.

Needs `PROSPEKTOR_TEST_DATABASE_URL`; skipped without it. Written on 2026-10-08 and NOT yet run.
"""

import asyncio

import pytest
from api_v2_fixtures import Stack, lead, stack  # noqa: F401  (`stack` is a fixture)
from sqlalchemy import text

from prospektor.core import ids
from prospektor.core.models import Contact
from prospektor.db import models, org_sessions
from prospektor.storage import source_calls, source_purge, source_usage
from prospektor.storage.leads import ENRICHED, MissingConnection, PgLeads

pytestmark = pytest.mark.asyncio

APOLLO = "apollo"
SHARED_CACHES = ("site_cache", "verification_cache", "email_finder_cache", "geocode_cache")


async def _connection(stack: Stack, org_id: str) -> str:
    connection_id = ids.new_id("conn")
    async with stack.owner() as session, session.begin():
        session.add(
            models.Connection(
                id=connection_id, org_id=org_id, provider=APOLLO, label="Apollo", auth_kind="oauth2",
                capabilities=["push"], external_account_id=f"team-{org_id}", credentials_enc=b"sealed", credentials_key_id="k1",
            )  # fmt: skip
        )
    return connection_id


async def _enriched(stack: Stack, org_id: str, tag: str) -> tuple[str, str, str]:
    """A finished search of the org with one lead Apollo answered for. Returns search, lead, connection."""
    connection_id = await _connection(stack, org_id)
    search_id, [lead_id] = await stack.seed_search(org_id, [lead(f"ov-{tag}", website=f"https://smile-{tag}.com.au")])
    async with stack.owner() as session, session.begin():
        await session.execute(
            text("UPDATE searches SET sources = ARRAY['overture','apollo'] WHERE id = :id"), {"id": search_id}
        )
    sessions = org_sessions(stack.worker, org_id)
    async with sessions() as session, session.begin():
        await PgLeads(session, org_id).add_enrichment(
            search_id, lead_id, APOLLO, connection_id=connection_id, record_id=f"apollo-{tag}",
            phones=[Contact(value="+61290001111", source=APOLLO, fetched="2026-10-08")],
            emails=[Contact(value=f"jane.smith@smile-{tag}.com.au", source=APOLLO, kind="personal", mx=True, fetched="2026-10-08")],
            attributes={"estimated_num_employees": 12, "person": {"name": "Jane Smith", "title": "Owner"}},
        )  # fmt: skip
    return search_id, lead_id, connection_id


async def _tagged(stack: Stack, org_id: str) -> tuple[int, int]:
    contacts = await stack.scalar("SELECT count(*) FROM lead_contacts WHERE org_id = :o AND source = 'apollo'", o=org_id)
    return contacts, await stack.scalar("SELECT count(*) FROM lead_sources WHERE org_id = :o AND source = 'apollo'", o=org_id)


async def test_pg_apollo_values_are_stored_as_the_orgs_under_its_connection(stack: Stack):
    search_id, lead_id, connection_id = await _enriched(stack, stack.org_a, "a")
    async with stack.owner() as session:
        contacts = (await session.execute(
            text("SELECT kind, value, key_scope, connection_id, via_source, email_kind, method, rank FROM lead_contacts "
                 "WHERE lead_id = :id AND source = 'apollo' ORDER BY kind"), {"id": lead_id}
        )).all()  # fmt: skip
        record = (await session.execute(
            text("SELECT key_scope, connection_id, source_record_id, match_rule, attributes FROM lead_sources "
                 "WHERE lead_id = :id AND source = 'apollo'"), {"id": lead_id}
        )).one()  # fmt: skip
        flags = (await session.execute(text("SELECT has_email, has_phone FROM leads WHERE id = :id"), {"id": lead_id})).one()

    assert [(row.kind, row.key_scope, row.connection_id, row.method) for row in contacts] == [
        ("email", "customer", connection_id, "enrichment"), ("phone", "customer", connection_id, "enrichment"),
    ]  # fmt: skip
    email, phone = contacts
    assert (email.email_kind, email.rank, phone.rank) == ("personal", 0, 1)  # after the lead's own phone
    assert (record.key_scope, record.connection_id, record.source_record_id, record.match_rule) == (
        "customer", connection_id, "apollo-a", ENRICHED,
    )  # fmt: skip
    assert record.attributes["person"]["name"] == "Jane Smith" and tuple(flags) == (True, True)

    sessions = org_sessions(stack.worker, stack.org_a)
    async with sessions() as session, session.begin():
        store = PgLeads(session, stack.org_a)
        assert await store.enriched_by(search_id, lead_id) == {APOLLO}
        # A repeat changes nothing.
        await store.add_enrichment(
            search_id, lead_id, APOLLO, connection_id=connection_id, record_id="apollo-a",
            phones=[Contact(value="+61290001111", source=APOLLO, fetched="2026-10-08")], emails=[], attributes={},
        )  # fmt: skip
    assert await _tagged(stack, stack.org_a) == (2, 1)


async def test_pg_a_value_is_never_stored_without_the_connection_that_fetched_it(stack: Stack):
    search_id, [lead_id] = await stack.seed_search(stack.org_a, [lead("ov-x", website="https://x.com.au")])
    sessions = org_sessions(stack.worker, stack.org_a)
    with pytest.raises(MissingConnection):
        async with sessions() as session, session.begin():
            await PgLeads(session, stack.org_a).add_enrichment(
                search_id, lead_id, APOLLO, connection_id="", record_id="r", phones=[], emails=[], attributes={}
            )
    assert await _tagged(stack, stack.org_a) == (0, 0)


async def test_pg_nothing_apollo_returned_is_in_a_shared_cache(stack: Stack):
    # The session's database is shared: other tests' rows stay, so count what this one adds.
    before = [await stack.scalar(f"SELECT count(*) FROM {table}") for table in SHARED_CACHES]
    await _enriched(stack, stack.org_a, "a")
    assert [await stack.scalar(f"SELECT count(*) FROM {table}") for table in SHARED_CACHES] == before


async def test_pg_another_org_sees_none_of_it(stack: Stack):
    _, lead_id, _ = await _enriched(stack, stack.org_a, "a")
    sessions = org_sessions(stack.worker, stack.org_b)
    async with sessions() as session, session.begin():
        seen = (await session.execute(text("SELECT count(*) FROM lead_contacts WHERE source = 'apollo'"))).scalar()
        records = (await session.execute(text("SELECT count(*) FROM lead_sources WHERE source = 'apollo'"))).scalar()
    assert (seen, records) == (0, 0)


async def test_pg_a_purge_removes_every_apollo_value_of_the_org_keeps_its_leads_and_nothing_of_another(stack: Stack):
    search_a, lead_a, _ = await _enriched(stack, stack.org_a, "a")
    search_b, lead_b, _ = await _enriched(stack, stack.org_b, "b")
    assert await _tagged(stack, stack.org_a) == await _tagged(stack, stack.org_b) == (2, 1)

    sessions = org_sessions(stack.worker, stack.org_a)
    async with sessions() as session, session.begin():
        assert await source_purge.tagged(session, stack.org_a, APOLLO) == (2, 1)
        purged = await source_purge.purge(session, stack.org_a, APOLLO)
    # Apollo only ever adds to a lead an open source describes: no lead goes.
    assert (purged.values, purged.leads) == (2, 0)
    assert await _tagged(stack, stack.org_a) == (0, 0) and await _tagged(stack, stack.org_b) == (2, 1)
    assert await stack.scalar("SELECT count(*) FROM leads WHERE search_id = :s", s=search_a) == 1
    async with stack.owner() as session:
        left = (await session.execute(text("SELECT kind, value, source FROM lead_contacts WHERE lead_id = :id ORDER BY kind"), {"id": lead_a})).all()
        flags = (await session.execute(text("SELECT has_email, has_phone, website FROM leads WHERE id = :id"), {"id": lead_a})).one()
    assert [(row.kind, row.source) for row in left] == [("phone", "overture"), ("website", "overture")]
    assert (flags.has_email, flags.has_phone, flags.website) == (False, True, "https://smile-a.com.au")


# The caps


async def _reserve(stack: Stack, org_id: str, search_id: str, calls: int, *, search_cap: int, month_cap: int | None):
    sessions = org_sessions(stack.worker, org_id)
    async with sessions() as session, session.begin():
        return await source_calls.reserve(session, org_id, search_id, APOLLO, calls, search_cap=search_cap, month_cap=month_cap)


async def _counts(stack: Stack, org_id: str, search_id: str) -> tuple[int, int]:
    sessions = org_sessions(stack.worker, org_id)
    async with sessions() as session, session.begin():
        return (
            await source_calls.spent(session, org_id, search_id, APOLLO),
            await source_usage.month_calls(session, org_id, APOLLO),
        )


async def test_pg_the_search_cap_holds_when_many_leads_reserve_at_once(stack: Stack):
    search_id, _ = await stack.seed_search(stack.org_a, [lead("ov-1")], status="running")
    answers = await asyncio.gather(*(_reserve(stack, stack.org_a, search_id, 1, search_cap=5, month_cap=None) for _ in range(20)))
    assert answers.count(None) == 5 and answers.count(source_calls.SEARCH_CAP) == 15
    assert await _counts(stack, stack.org_a, search_id) == (5, 5)


async def test_pg_the_month_cap_holds_across_the_orgs_searches_and_is_counted_per_org(stack: Stack):
    first, _ = await stack.seed_search(stack.org_a, [lead("ov-1")], status="running")
    second, _ = await stack.seed_search(stack.org_a, [lead("ov-2")], status="running")
    other, _ = await stack.seed_search(stack.org_b, [lead("ov-3")], status="running")
    asked = [_reserve(stack, stack.org_a, search, 1, search_cap=50, month_cap=6) for search in (first, second) * 10]
    answers = await asyncio.gather(*asked)
    assert answers.count(None) == 6 and answers.count(source_calls.MONTH_CAP) == 14
    spent_first, month = await _counts(stack, stack.org_a, first)
    spent_second, _ = await _counts(stack, stack.org_a, second)
    assert spent_first + spent_second == month == 6
    # Another organisation's month is its own.
    assert await _reserve(stack, stack.org_b, other, 3, search_cap=50, month_cap=6) is None
    assert await _counts(stack, stack.org_b, other) == (3, 3)


async def test_pg_a_reservation_larger_than_the_room_takes_nothing_and_what_is_unused_comes_back(stack: Stack):
    search_id, _ = await stack.seed_search(stack.org_a, [lead("ov-1")], status="running")
    assert await _reserve(stack, stack.org_a, search_id, 3, search_cap=2, month_cap=None) == source_calls.SEARCH_CAP
    assert await _counts(stack, stack.org_a, search_id) == (0, 0)
    assert await _reserve(stack, stack.org_a, search_id, 3, search_cap=3, month_cap=None) is None
    sessions = org_sessions(stack.worker, stack.org_a)
    async with sessions() as session, session.begin():
        await source_calls.hand_back(session, stack.org_a, search_id, APOLLO, 2)
    assert await _counts(stack, stack.org_a, search_id) == (1, 1)
    assert await _reserve(stack, stack.org_a, search_id, 2, search_cap=3, month_cap=None) is None


async def test_pg_the_count_goes_with_its_search(stack: Stack):
    search_id, _ = await stack.seed_search(stack.org_a, [], status="running")
    assert await _reserve(stack, stack.org_a, search_id, 1, search_cap=5, month_cap=None) is None
    async with stack.owner() as session, session.begin():
        await session.execute(text("DELETE FROM searches WHERE id = :id"), {"id": search_id})
    assert await stack.scalar("SELECT count(*) FROM search_source_calls WHERE search_id = :id", id=search_id) == 0
