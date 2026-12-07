"""The Postgres ports of the search stages. Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it.

Tests share one migrated database, so each uses its own org, search, URLs and addresses.
"""

import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from test_crawl import SITE, fetcher_for
from test_pipeline import (  # noqa: F401  (fixture: a home with a local Overture cache)
    FakeVerifier,
    home,
)
from test_stages import dataset_lead, mx_is_fine

from prospektor.core import ids
from prospektor.core.models import Contact, Found, IcpSignals, Lead, MailProfile, SiteResult
from prospektor.core.suppression import normalise
from prospektor.crawl.robots import Robots
from prospektor.db import create_engine, create_session_factory, models
from prospektor.pipeline.events import (
    VERIFIER,
    DiscoverCompleted,
    SearchStarted,
    StageProgress,
    StageStarted,
    Tick,
    parse_event,
)
from prospektor.pipeline.local import Parts, run_local
from prospektor.pipeline.local_ports import OvertureExtract
from prospektor.pipeline.models import (
    MergeOutcome,
    Place,
    Plan,
    Removed,
    ResolveOutcome,
    Search,
    Tally,
)
from prospektor.pipeline.stages.crawl import crawl, crawlable
from prospektor.pipeline.stages.enrich import enrich
from prospektor.pipeline.stages.finalize import finalize
from prospektor.pipeline.stages.merge import merge
from prospektor.pipeline.stages.plan import plan
from prospektor.pipeline.stages.resolve import resolve
from prospektor.storage.caches import (
    PgGeocodeCache,
    PgSiteCache,
    PgVerificationCache,
    email_hash,
    url_key,
)
from prospektor.storage.events import PgEvents
from prospektor.storage.lane import Lane
from prospektor.storage.leads import PgLeads
from prospektor.storage.ports import build_ports
from prospektor.storage.scratch import KvScratch, MemoryKeyValue
from prospektor.storage.searches import (
    SearchRepo,
    load_search,
    search_params,
    task_result,
)
from prospektor.storage.suppression import load_suppression

pytestmark = pytest.mark.asyncio

NOON = datetime(2026, 10, 4, 12, tzinfo=UTC)
PLACE = Place(name="Sydney, NSW", lat=-33.87, lng=151.21, bbox={"west": 151, "south": -34, "east": 152, "north": -33})


def token() -> str:
    return secrets.token_hex(5)


def at(when: datetime):
    return lambda: when


@pytest_asyncio.fixture
async def sessions(pk_migrated_database_url):
    engine = create_engine(pk_migrated_database_url)
    yield create_session_factory(engine)
    await engine.dispose()


async def new_org(sessions) -> str:
    org_id = ids.new_id("org")
    async with sessions() as session, session.begin():
        session.add(models.Org(id=org_id, name="Storage ports"))
    return org_id


async def new_search(sessions, org_id: str, **params) -> Search:
    search = Search(id=ids.new_id("srch"), category="dentist", region="-33.8688,151.2093", radius_km=5, **params)
    async with sessions() as session, session.begin():
        session.add(
            models.Search(
                id=search.id, org_id=org_id, origin="api", status="running", stage="planning",
                params=search_params(search) | {"name": "not a stage's business"},
                category_query=search.category, region_query=search.region, lead_limit=search.limit,
                sources=["overture"],
            )  # fmt: skip
        )
    return search


@pytest_asyncio.fixture
async def org_id(sessions) -> str:
    return await new_org(sessions)


@pytest_asyncio.fixture
async def search(sessions, org_id) -> Search:
    return await new_search(sessions, org_id)


def site_lead(record_id="1", **fields) -> Lead:
    """A dataset lead on a site no other test uses."""
    domain = f"{token()}.com.au"
    return dataset_lead(record_id, **{"website": f"http://{domain}/", "domain": domain} | fields)


async def count(sessions, table, **where) -> int:
    async with sessions() as session:
        statement = select(func.count()).select_from(table).filter_by(**where)
        return (await session.execute(statement)).scalar_one()


# The lane


async def test_lane_scopes_every_transaction_to_the_org(sessions, org_id):
    setting = text("SELECT current_setting('app.org_id', true)")
    async with sessions() as session:
        lane = Lane(session, org_id)
        assert (await lane.execute(setting)).scalar_one() == org_id
        await session.commit()
        assert (await session.execute(setting)).scalar_one() in (None, "")
        await session.rollback()
        assert (await lane.execute(setting)).scalar_one() == org_id


# Leads


async def test_add_issues_deterministic_lead_ids_and_twice_adds_nothing(sessions, org_id, search):
    first, second = site_lead("ov-1"), site_lead("ov-2", name="Bay Dental", confidence=0.7, phones=[], emails=[])
    async with sessions() as session:
        leads = PgLeads(session, org_id)
        issued = await leads.add(search.id, [first, second])
        await session.commit()
        created_at = (await session.get(models.Search, search.id)).created_at

        assert issued == [ids.lead_id(search.id, ids.place_key("overture", key), created_at) for key in ("ov-1", "ov-2")]
        assert issued[0] == await leads.lead_id(search.id, "overture", "ov-1")
        await leads.set_score(search.id, issued[0], score=80, reasons=["fits"], signals=None)
        # The same candidates again, in another order: same ids, nothing new, nothing reset.
        assert await leads.add(search.id, [second, first]) == issued[::-1]
        await session.commit()

        stored = await leads.list(search.id)
        assert [lead.id for lead in stored] == issued
        assert (stored[0].icp_score, stored[0].name, stored[1].name) == (80, "Smile Dental", "Bay Dental")
    assert await count(sessions, models.Lead, search_id=search.id) == 2
    assert await count(sessions, models.LeadSource, search_id=search.id) == 2
    # One website, one phone and one email for the first lead; one website for the second.
    assert await count(sessions, models.LeadContact, search_id=search.id) == 4


async def test_a_lead_round_trips_with_its_provenance(sessions, org_id, search):
    lead = site_lead(
        "ov-1", category="dental_clinic", address="1 George St", region="NSW", socials=["https://fb.com/smile"],
        phones=[Contact(value="+61255509094", fetched="2026-09-23", confirmed=True)],
        emails=[
            Contact(value="info@smile.com.au", kind="generic", fetched="2026-09-23", mx=True, verification="ok"),
            Contact(value="jo@smile.com.au", source="crawl", page="http://smile.com.au/team", kind="personal", fetched="2026-10-04"),
        ],
        icp_score=70, icp_reasons=["implants"], icp_signals=IcpSignals(services=["implants"], online_booking=True),
        outreach_angle="booking", outreach_opener="Hi",
    )  # fmt: skip
    async with sessions() as session:
        leads = PgLeads(session, org_id, releases={"overture": "2026-09-23.1"})
        [lead_id] = await leads.add(search.id, [lead])
        await session.commit()
        stored = await leads.get(search.id, lead_id)

        assert stored.confidence == pytest.approx(0.9)  # `real` in Postgres
        same = {"id": lead_id, "confidence": stored.confidence}
        assert stored == lead.model_copy(update=same)
        assert await leads.get(search.id, "ov-1") is None and await leads.get("srch_other", lead_id) is None

        rows = (await session.execute(select(models.LeadContact).where(models.LeadContact.lead_id == lead_id))).scalars()
        by_value = {row.value: row for row in rows}
        crawled, dataset = by_value["jo@smile.com.au"], by_value["info@smile.com.au"]
        assert (crawled.source, crawled.page_url, crawled.method, crawled.key_scope) == (
            "site_crawl", "http://smile.com.au/team", None, "platform",
        )  # fmt: skip
        assert (dataset.source, dataset.method, dataset.source_release) == ("overture", "dataset", "2026-09-23.1")
        assert dataset.fetched_at == datetime(2026, 9, 23, tzinfo=UTC) and dataset.verified_at is not None
        assert {row.kind for row in by_value.values()} == {"website", "social", "phone", "email"}

        row = await session.get(models.Lead, lead_id)
        assert (row.has_website, row.has_phone, row.has_email, row.has_verified_email) == (True, True, True, True)
        assert (row.core_source, row.place_key, row.position) == ("overture", ids.place_key("overture", "ov-1"), 0)


async def test_set_contacts_replaces_and_twice_is_harmless(sessions, org_id, search):
    lead = site_lead()
    crawled = Contact(value="reception@smile.com.au", source="crawl", page=lead.website + "contact", kind="generic", fetched="2026-10-04")
    confirmed = lead.phones[0].model_copy(update={"confirmed": True, "fetched": "2026-10-04"})
    async with sessions() as session:
        leads = PgLeads(session, org_id)
        [lead_id] = await leads.add(search.id, [lead])
        await PgSiteCache(session).put(SiteResult(url=lead.website, status="ok", text="We do implants."))
        for _ in range(2):
            await leads.set_contacts(
                search.id, lead_id, phones=[confirmed], emails=[*lead.emails, crawled], crawl_status="ok", site_text="ignored"
            )  # fmt: skip
            await session.commit()

        stored = await leads.get(search.id, lead_id)
        assert stored.phones == [confirmed] and stored.emails == [*lead.emails, crawled]
        # The text is the shared cache's, not a copy on the lead.
        assert (stored.crawl_status, stored.site_text) == ("ok", "We do implants.")
        assert [lead.site_text for lead in await leads.list(search.id)] == ["We do implants."]
        assert await count(sessions, models.LeadContact, lead_id=lead_id, kind="email") == 2

        await leads.set_contacts(search.id, lead_id, phones=[], emails=[], crawl_status="error", site_text=None)
        await session.commit()
        row = await session.get(models.Lead, lead_id, populate_existing=True)
        assert (row.has_phone, row.has_email, row.has_website, row.crawl_status) == (False, False, True, "error")
        assert (await leads.get(search.id, lead_id)).site_text is None
        # A lead that is not there (deleted by a cancel) is not an error.
        await leads.set_contacts(search.id, "lead_missing", phones=[], emails=[], crawl_status=None, site_text=None)


async def test_answers_removal_score_opener_and_order(sessions, org_id, search):
    one = site_lead("1", emails=[Contact(value="a@smile.com.au"), Contact(value="b@smile.com.au")])
    two, three = site_lead("2", emails=[]), site_lead("3", emails=[])
    async with sessions() as session:
        leads = PgLeads(session, org_id)
        first, second, third = await leads.add(search.id, [one, two, three])
        answers = [
            Contact(value="a@smile.com.au", mx=True, verification="ok"),
            Contact(value="never-stored@smile.com.au", mx=True, verification="ok"),
        ]
        await leads.set_emails(search.id, first, answers)
        await session.commit()

        # Answers land on the addresses named; none is added and none removed.
        emails = (await leads.get(search.id, first)).emails
        assert [(e.value, e.mx, e.verification) for e in emails] == [
            ("a@smile.com.au", True, "ok"), ("b@smile.com.au", None, None),
        ]  # fmt: skip
        assert (await session.get(models.Lead, first, populate_existing=True)).has_verified_email

        await leads.remove_emails(search.id, first, ["a@smile.com.au"])
        row = await session.get(models.Lead, first, populate_existing=True)
        assert (row.has_email, row.has_verified_email) == (True, False)

        signals = IcpSignals(services=["implants"], size="6 dentists")
        await leads.set_score(search.id, second, score=90, reasons=["site"], signals=signals)
        await leads.set_opener(search.id, second, angle="booking", opener="Hi Smile")
        await leads.set_order(search.id, [third, second, first])
        await session.commit()

        stored = await leads.list(search.id)
        assert [lead.id for lead in stored] == [third, second, first]
        assert (stored[1].icp_score, stored[1].icp_reasons, stored[1].icp_signals) == (90, ["site"], signals)
        assert (stored[1].outreach_angle, stored[1].outreach_opener) == ("booking", "Hi Smile")
        assert [email.value for email in stored[2].emails] == ["b@smile.com.au"]


async def test_a_mail_profile_is_kept_beside_other_attributes_and_reads_back(sessions, org_id, search):
    profile = MailProfile(provider="microsoft", provider_name="Microsoft 365", spf=True, dmarc="quarantine", sender="SendGrid")
    async with sessions() as session, session.begin():
        leads = PgLeads(session, org_id)
        [lead_id] = await leads.add(search.id, [site_lead("ov-mail")])
        await session.execute(text("UPDATE leads SET attributes = '{\"kept\": 1}' WHERE id = :id"), {"id": lead_id})
        await leads.set_mail(search.id, lead_id, profile)
        await leads.set_mail(search.id, lead_id, profile)

    async with sessions() as session:
        assert (await PgLeads(session, org_id).get(search.id, lead_id)).mail == profile
        kept = (await session.execute(text("SELECT attributes FROM leads WHERE id = :id"), {"id": lead_id})).scalar_one()
    assert kept["kept"] == 1 and kept["mail"]["provider"] == "microsoft"


async def test_two_resolves_at_once_store_each_lead_once(sessions, org_id, search):
    candidates = [site_lead(str(n), name=f"Dental {n}") for n in range(40)]

    async def one_resolve() -> list[str]:
        async with sessions() as session:
            issued = await PgLeads(session, org_id).add(search.id, candidates)
            await session.commit()
            return issued

    first, second = await asyncio.gather(one_resolve(), one_resolve())
    assert first == second and len(set(first)) == 40
    assert await count(sessions, models.Lead, search_id=search.id) == 40
    assert await count(sessions, models.LeadSource, search_id=search.id) == 40
    assert await count(sessions, models.LeadContact, search_id=search.id) == 120


async def test_a_merge_and_an_enrich_of_one_lead_do_not_undo_each_other(sessions, org_id, search):
    lead = site_lead()
    crawled = Contact(value="reception@smile.com.au", source="crawl", kind="generic", fetched="2026-10-04")
    async with sessions() as session:
        [lead_id] = await PgLeads(session, org_id).add(search.id, [lead])
        await session.commit()

    async with sessions() as merging, sessions() as enriching:
        merger, enricher = PgLeads(merging, org_id), PgLeads(enriching, org_id)
        # Both read the lead as resolve left it.
        read_by_merge = await merger.get(search.id, lead_id)
        read_by_enrich = await enricher.get(search.id, lead_id)
        await merging.rollback()
        await enriching.rollback()

        # The enrich holds the lead's lock, so the merge waits for it to commit.
        answered = [email.model_copy(update={"mx": True, "verification": "ok"}) for email in read_by_enrich.emails]
        await enricher.set_emails(search.id, lead_id, answered)
        merge_write = asyncio.create_task(
            merger.set_contacts(
                search.id, lead_id, phones=read_by_merge.phones, emails=[*read_by_merge.emails, crawled],
                crawl_status="ok", site_text=None,
            )  # fmt: skip
        )
        done, _ = await asyncio.wait({merge_write}, timeout=0.3)
        assert not done
        await enriching.commit()
        await merge_write
        await merging.commit()

        # The merge wrote from a stale read, and the answers the enrich stored are still there.
        emails = (await merger.get(search.id, lead_id)).emails
        assert [(e.value, e.mx, e.verification) for e in emails] == [
            ("info@smile.com.au", True, "ok"), ("reception@smile.com.au", None, None),
        ]  # fmt: skip

        # A second enrich, still holding its read from before the merge, does not remove the crawled address.
        await enricher.set_emails(search.id, lead_id, [email.model_copy(update={"mx": False}) for email in answered])
        await enriching.commit()
        await merging.rollback()
        emails = (await merger.get(search.id, lead_id)).emails
        assert [(e.value, e.mx, e.verification) for e in emails] == [
            ("info@smile.com.au", False, "ok"), ("reception@smile.com.au", None, None),
        ]  # fmt: skip


async def test_merges_and_enriches_racing_leave_every_address_and_answer(sessions, org_id, search):
    lead = site_lead()
    crawled = Contact(value="reception@smile.com.au", source="crawl", kind="generic", fetched="2026-10-04")
    async with sessions() as session:
        [lead_id] = await PgLeads(session, org_id).add(search.id, [lead])
        await session.commit()

    async def merge_once() -> None:
        async with sessions() as session:
            await PgLeads(session, org_id).set_contacts(
                search.id, lead_id, phones=lead.phones, emails=[*lead.emails, crawled], crawl_status="ok", site_text=None
            )  # fmt: skip
            await session.commit()

    async def enrich_once() -> None:
        async with sessions() as session:
            answers = [email.model_copy(update={"mx": True, "verification": "ok"}) for email in lead.emails]
            await PgLeads(session, org_id).set_emails(search.id, lead_id, answers)
            await session.commit()

    await asyncio.gather(*(writer() for writer in (merge_once, enrich_once) * 6))
    async with sessions() as session:
        emails = (await PgLeads(session, org_id).get(search.id, lead_id)).emails
    assert [(e.value, e.mx, e.verification) for e in emails] == [
        ("info@smile.com.au", True, "ok"), ("reception@smile.com.au", None, None),
    ]  # fmt: skip


async def test_leads_of_another_org_are_not_found(sessions, org_id, search):
    other = await new_org(sessions)
    async with sessions() as session:
        [lead_id] = await PgLeads(session, org_id).add(search.id, [site_lead()])
        await session.commit()
        with pytest.raises(LookupError):
            await PgLeads(session, other).list(search.id)
        assert await PgLeads(session, other).get(search.id, lead_id) is None


# Events


async def test_events_are_stored_with_their_sentence_and_ticks_are_not(sessions, org_id, search):
    published, allowed = [], iter([True, False])

    async def publish(search_id, seq, event):
        published.append((seq, event.type))

    async def gate(search_id, stage):
        return (search_id, stage) == (search.id, "crawl") and next(allowed)

    async with sessions() as session:
        events = PgEvents(session, org_id, publish=publish, allow_progress=gate)
        await events.emit(search.id, SearchStarted())
        await events.emit(search.id, StageStarted(stage="crawl", total=3, cached=1))
        await events.emit(search.id, Tick(stage="crawl", done=1, total=3))
        await events.emit(search.id, StageProgress(stage="crawl", done=2, total=3))
        await events.emit(search.id, StageProgress(stage="crawl", done=3, total=3))  # inside the 2 s throttle
        await session.commit()

        rows = (await session.execute(
            select(models.SearchEvent).where(models.SearchEvent.search_id == search.id).order_by(models.SearchEvent.seq)
        )).scalars().all()  # fmt: skip
        assert [(row.seq, row.type, row.stage) for row in rows] == [
            (1, "search.started", None), (2, "stage.started", "crawl"), (3, "stage.progress", "crawl"),
        ]  # fmt: skip
        assert rows[1].message == "Crawling 3 websites (1 already cached)..." and rows[1].org_id == org_id
        assert parse_event(rows[1].type, rows[1].data) == StageStarted(stage="crawl", total=3, cached=1)
        assert published == [(1, "search.started"), (2, "stage.started"), (None, "tick"), (3, "stage.progress")]
        row = await session.get(models.Search, search.id)
        assert (row.event_seq, row.last_progress_at is not None) == (3, True)

        with pytest.raises(LookupError):
            await PgEvents(session, org_id).emit("srch_missing", SearchStarted())


async def test_seq_is_gapless_and_in_commit_order_under_concurrent_emitters(sessions, org_id, search):
    committed = []

    async def emitter(name: int) -> None:
        for step in range(5):
            async with sessions() as session:
                published = []

                async def publish(search_id, seq, event):
                    published.append(seq)  # noqa: B023 - the closure runs within its own iteration

                await PgEvents(session, org_id, publish=publish).emit(
                    search.id, DiscoverCompleted(found=name, leads=step)
                )
                # A rolled-back emitter leaves no gap: its number is issued again.
                if step == 2:
                    await session.rollback()
                    continue
                await session.commit()
                committed.extend(published)

    await asyncio.gather(*(emitter(name) for name in range(8)))
    async with sessions() as session:
        stored = (await session.execute(
            select(models.SearchEvent.seq).where(models.SearchEvent.search_id == search.id).order_by(models.SearchEvent.seq)
        )).scalars().all()  # fmt: skip
        assert stored == list(range(1, 33)) == committed
        assert (await session.get(models.Search, search.id)).event_seq == 32


# Shared caches


async def test_site_cache_follows_v1_freshness_rules(sessions):
    url = f"HTTP://{token()}.Example.com:80/#top"
    dead = f"http://{token()}.example.com/"
    result = SiteResult(
        url=url, status="ok", pages=2, text="Implants.", fetched="2026-10-04",
        emails=[Found(value="a@x.com", page=url, method="mailto", near_phones=["1"], near_postcode="2000")],
        phones=[Found(value="0255509094", page=url, method="tel")],
    )  # fmt: skip
    async with sessions() as session:
        cache = PgSiteCache(session, now=at(NOON))
        assert await cache.get(url) is None
        await cache.put(result)
        await cache.put(SiteResult(url=dead, status="error"))
        await session.commit()

        assert await cache.get(url, need_text=True) == result
        # The key ignores case, the default port, the fragment and a trailing slash; the caller's URL comes back.
        same_site = url_key(url) + "/"
        assert url_key(same_site) == url_key(url) and (await cache.get(same_site)).url == same_site
        assert await cache.get(dead) is None  # errors are never cached

        row = await session.get(models.SiteCache, url_key(url))
        assert (row.domain, row.source, row.browser_tried, row.extractor_version) == ("example.com", "site_crawl", False, 1)
        assert row.expires_at - row.fetched_at == timedelta(days=30)
        assert await PgSiteCache(session, now=at(NOON + timedelta(days=31))).get(url) is None

        # A result cached before text capture is stale only for a caller that needs the text.
        await cache.put(result.model_copy(update={"text": None}))
        assert await cache.get(url) and await cache.get(url, need_text=True) is None

        # A block is final unless the browser tier has not had its try.
        await cache.put(result.model_copy(update={"status": "blocked", "emails": [], "phones": []}))
        assert (await cache.get(url)).status == "blocked" and await cache.get(url, retry_blocked=True) is None
        await cache.put(result.model_copy(update={"status": "blocked"}), browser=True)
        assert (await cache.get(url, retry_blocked=True)).status == "blocked"
        assert (await session.get(models.SiteCache, url_key(url), populate_existing=True)).expires_at == NOON + timedelta(days=7)


async def test_two_crawlers_of_one_url_leave_the_newer_result(sessions):
    url = f"http://{token()}.example.com/"
    older = SiteResult(url=url, status="ok", text="older")
    newer = SiteResult(url=url, status="ok", text="newer")

    async with sessions() as early, sessions() as late:
        # The later crawl commits first; the earlier one must not overwrite it.
        await PgSiteCache(late, now=at(NOON + timedelta(minutes=1))).put(newer)
        early_put = asyncio.create_task(PgSiteCache(early, now=at(NOON)).put(older))
        done, _ = await asyncio.wait({early_put}, timeout=0.3)
        assert not done  # it waits on the row the other transaction holds
        await late.commit()
        await early_put
        await early.commit()
        assert (await PgSiteCache(early, now=at(NOON)).get(url)).text == "newer"

    async def crawler(minute: int) -> None:
        async with sessions() as session:
            result = SiteResult(url=url, status="ok", text=f"minute {minute}")
            await PgSiteCache(session, now=at(NOON + timedelta(minutes=minute))).put(result)
            await session.commit()

    await asyncio.gather(*(crawler(minute) for minute in (5, 9, 2, 7, 3, 8)))
    async with sessions() as session:
        assert (await PgSiteCache(session, now=at(NOON)).get(url)).text == "minute 9"
    assert await count(sessions, models.SiteCache, url_key=url_key(url)) == 1


async def test_verification_cache_keeps_hashes_and_refuses_what_may_not_be_shared(sessions):
    address = f"Info@{token()}.com.au"
    async with sessions() as session:
        cache = PgVerificationCache(session, now=at(NOON))
        assert await cache.get(address) is None
        await cache.put(address, VERIFIER, "catch_all")
        await session.commit()

        assert await cache.get(address.lower()) == "catch_all"
        assert await PgVerificationCache(session, now=at(NOON + timedelta(days=31))).get(address) is None
        row = await session.get(models.VerificationCache, hashlib.sha256(address.lower().encode()).digest())
        assert (row.provider, row.status, row.checked_at) == (VERIFIER, "catch_all", NOON)

        for provider, status in (("prospeo", "ok"), ("fake", "ok"), (VERIFIER, "unknown")):
            with pytest.raises(ValueError):
                await cache.put(address, provider, status)
        # The table agrees: the CHECK is the last line, the port the first.
        with pytest.raises(IntegrityError):
            await session.execute(
                models.VerificationCache.__table__.insert().values(
                    email_hash=email_hash("x@" + token()), provider="prospeo", status="ok", checked_at=NOON, expires_at=NOON
                )
            )  # fmt: skip


async def test_concurrent_cache_upserts_keep_one_row_and_the_newest_answer(sessions):
    address, key = f"info@{token()}.com.au", f"sydney {token()}"

    async def verify(minute: int, status: str) -> None:
        async with sessions() as session:
            await PgVerificationCache(session, now=at(NOON + timedelta(minutes=minute))).put(address, VERIFIER, status)
            await session.commit()

    async def geocode(minute: int) -> None:
        async with sessions() as session:
            place = PLACE.model_copy(update={"name": f"minute {minute}"})
            await PgGeocodeCache(session, now=at(NOON + timedelta(minutes=minute))).put(key, place)
            await session.commit()

    answers = [(4, "ok"), (9, "invalid"), (1, "catch_all"), (6, "disposable"), (3, "ok")]
    await asyncio.gather(*(verify(*answer) for answer in answers), *(geocode(minute) for minute in (4, 9, 1, 6, 3)))

    async with sessions() as session:
        assert await PgVerificationCache(session, now=at(NOON)).get(address) == "invalid"
        assert (await PgGeocodeCache(session, now=at(NOON)).get(key)).name == "minute 9"
    assert await count(sessions, models.VerificationCache, email_hash=email_hash(address)) == 1
    assert await count(sessions, models.GeocodeCache, query_key=key) == 1


async def test_geocode_cache_round_trips_a_place(sessions):
    key = f"sydney nsw {token()}"
    async with sessions() as session:
        cache = PgGeocodeCache(session, now=at(NOON))
        assert await cache.get(key) is None
        await cache.put(key, PLACE)
        await session.commit()
        assert await cache.get(key) == PLACE
        assert await PgGeocodeCache(session, now=at(NOON + timedelta(days=181))).get(key) is None
        row = await session.get(models.GeocodeCache, key)
        assert (row.provider, row.found, row.raw["name"]) == ("nominatim", True, "Sydney, NSW")


# Suppression and scratch


async def test_suppression_is_the_orgs_entries_plus_the_global_list(sessions, org_id):
    other, tag = await new_org(sessions), token()
    entries = [
        (org_id, f"optout@{tag}-mine.com.au", "manual"),
        (None, f"{tag}-global.com.au", "operator"),
        (other, f"{tag}-theirs.com.au", "manual"),
    ]
    async with sessions() as session, session.begin():
        for owner, value, source in entries:
            kind, normalised = normalise(value)
            digest = hashlib.sha256(normalised.encode()).digest()
            session.add(models.SuppressionEntry(org_id=owner, kind=kind, value_hash=digest, source=source))

    async with sessions() as session:
        suppression = await load_suppression(session, org_id)
    assert suppression.blocks_email(f" OptOut@{tag}-mine.com.au") and not suppression.blocks_email(f"other@{tag}-mine.com.au")
    # A suppressed domain covers its sites, its subdomains and every address on it.
    assert suppression.blocks_site(f"https://www.{tag}-global.com.au/contact")
    assert suppression.blocks_email(f"info@mail.{tag}-global.com.au")
    assert not suppression.blocks_site(f"https://{tag}-theirs.com.au") and not suppression.blocks_site(None)
    with pytest.raises(TypeError):
        suppression.add("someone@example.com")


async def test_scratch_keeps_the_postcode_map_until_it_expires():
    clock = [0.0]
    scratch = KvScratch(MemoryKeyValue(clock=lambda: clock[0]), ttl=60)
    assert await scratch.postcodes("srch_1") == {}
    await scratch.save_postcodes("srch_1", {"sydney": {"2000", "2001"}, "perth": set()})

    clock[0] = 50
    assert await scratch.postcodes("srch_1") == {"sydney": {"2000", "2001"}, "perth": set()}
    clock[0] = 100  # the read at 50 restarted the expiry
    assert await scratch.postcodes("srch_1") and await scratch.postcodes("srch_2") == {}
    clock[0] = 200
    assert await scratch.postcodes("srch_1") == {}


# The search row


async def test_search_repo_loads_the_request_and_keeps_the_plan(sessions, org_id):
    search = await new_search(sessions, org_id, limit=25, icp="implant clinics", verify=True, include_personal=True)
    the_plan = Plan(
        region={"name": "Sydney", "lat": -33.87, "lng": 151.21, "radius_km": 5,
                "bbox": {"west": 151, "south": -34, "east": 152, "north": -33}},
        categories=["dental_clinic"], releases={"overture": "2026-09-23.1"},
    )  # fmt: skip
    async with sessions() as session:
        repo = SearchRepo(session, org_id)
        assert await repo.load(search.id) == search == await load_search(session, search.id)
        assert await repo.load_plan(search.id) is None
        await repo.save_plan(search.id, the_plan)
        await repo.record_resolved(search.id, found=7, leads=3)
        await session.commit()
        assert await repo.load_plan(search.id) == the_plan
        row = await session.get(models.Search, search.id)
        assert (row.region_name, row.categories, row.found_count, row.lead_count) == ("Sydney", ["dental_clinic"], 7, 3)

        with pytest.raises(LookupError):
            await SearchRepo(session, await new_org(sessions)).load(search.id)
        with pytest.raises(LookupError):
            await load_search(session, "srch_missing")


async def test_search_stage_only_moves_forward_and_finish_happens_once(sessions, org_id, search):
    async with sessions() as session:
        repo = SearchRepo(session, org_id)

        async def stage() -> tuple[str, str]:
            row = await session.get(models.Search, search.id, populate_existing=True)
            return row.status, row.stage

        assert await repo.enter(search.id, "discovering") and await repo.enter(search.id, "processing")
        # A late resolve, or a repeated merge, does not move it back.
        assert not await repo.enter(search.id, "discovering") and await repo.enter(search.id, "processing")
        assert await stage() == ("running", "processing")
        assert await repo.enter(search.id, "finalizing")

        assert await repo.finish(search.id, "done", {"leads": 3}, leads=3)
        assert not await repo.finish(search.id, "partial", {"leads": 0}, leads=0)
        assert not await repo.enter(search.id, "finalizing") and not await repo.fail(search.id, "late", "too late")
        row = await session.get(models.Search, search.id, populate_existing=True)
        assert (row.status, row.stage, row.summary, row.lead_count) == ("done", "done", {"leads": 3}, 3)
        assert row.finished_at is not None

    failing = await new_search(sessions, org_id)
    async with sessions() as session:
        assert await SearchRepo(session, org_id).fail(failing.id, "region_not_found", "No place called Atlantis")
        row = await session.get(models.Search, failing.id)
        assert (row.status, row.error_code, row.error_message) == ("failed", "region_not_found", "No place called Atlantis")


async def store_task(session, org_id, search_id, lead_id, stage, outcome) -> None:
    """What a handler does when it completes a task: the stage's outcome goes into the task row."""
    session.add(
        models.SearchTask(
            search_id=search_id, lead_id=lead_id, stage=stage, org_id=org_id, queue="search",
            state="succeeded", result=task_result(outcome),
        )  # fmt: skip
    )
    await session.flush()


async def test_tally_is_folded_from_the_task_rows_and_the_leads(sessions, org_id, search):
    shared = site_lead("1")
    branch = site_lead("2", website=shared.website, domain=shared.domain)
    async with sessions() as session:
        leads, repo = PgLeads(session, org_id), SearchRepo(session, org_id)
        first, second, third = await leads.add(search.id, [shared, branch, site_lead("3")])
        for lead_id, status in ((first, "ok"), (second, "ok"), (third, "blocked")):
            await leads.set_contacts(search.id, lead_id, phones=[], emails=[], crawl_status=status, site_text=None)

        resolved = ResolveOutcome(
            found=9, lead_ids=[first, second, third], emails_before_crawl=3, phones_before_crawl=2, removed=Removed(leads=1)
        )  # fmt: skip
        await store_task(session, org_id, search.id, "", "resolve", resolved)
        await store_task(session, org_id, search.id, first, "merge", MergeOutcome(crawl_status="ok", removed=Removed(personal_emails=2)))
        session.add(models.SearchTask(search_id=search.id, lead_id=second, stage="crawl", org_id=org_id, queue="crawl", state="failed"))
        await session.commit()

        tally = await repo.tally(search.id)
        assert tally == Tally(
            found=9, emails_before_crawl=3, phones_before_crawl=2, removed=Removed(leads=1, personal_emails=2),
            crawl_statuses={"ok": 1, "blocked": 1},  # two branches on one site count once
        )  # fmt: skip
        assert "lead_ids" not in (await session.get(models.SearchTask, (search.id, "", "resolve"))).result


# The stages, end to end


class Verifier(FakeVerifier):
    name = VERIFIER


async def crawl_site(url, fetcher, robots, delay):
    if "baydental" in url:
        raise ValueError("odd response")
    today = datetime.now(UTC).date().isoformat()
    return SiteResult(
        url=url, status="ok", fetched=today, text="We do implants.",
        emails=[Found(value="hello@smile.com.au", page=url, method="mailto")],
    )  # fmt: skip


async def test_the_stages_on_postgres_give_what_the_local_runner_gives(sessions, org_id, home):  # noqa: F811
    answers = {"info@smile.com.au": "ok", "hello@smile.com.au": "ok"}
    asked = Search(category="dentist", region="-33.8688,151.2093", radius_km=5, verify=True)
    local_verifier = Verifier(answers)
    parts = Parts(crawl_site=crawl_site, check_mx=mx_is_fine, crawl_delay=0, make_verifier=lambda: local_verifier)
    expected = await asyncio.to_thread(run_local, asked, home, parts=parts)

    search = await new_search(sessions, org_id, verify=True)
    fetcher = fetcher_for(SITE)
    tally, published = Tally(), []

    async def publish(search_id, seq, event):
        published.append(seq)

    async with sessions() as session:
        repo = SearchRepo(session, org_id)
        ports = await build_ports(
            session, org_id, places=OvertureExtract(home), scratch=KvScratch(MemoryKeyValue()),
            check_mx=mx_is_fine, verifier=Verifier(answers), publish=publish,
        )  # fmt: skip
        assert await load_search(session, search.id) == search

        await repo.save_plan(search.id, await plan(search, ports))
        await session.commit()
        the_plan = await repo.load_plan(search.id)

        await repo.enter(search.id, "discovering")
        resolved = await resolve(search, the_plan, ports)
        await repo.record_resolved(search.id, found=resolved.found, leads=len(resolved.lead_ids))
        await store_task(session, org_id, search.id, "", "resolve", resolved)
        await session.commit()
        # A repeated resolve changes nothing.
        assert await resolve(search, the_plan, ports) == resolved
        tally.resolved(resolved)

        await repo.enter(search.id, "processing")
        statuses = {}
        for lead in await ports.leads.list(search.id):
            assert lead.id in resolved.lead_ids
            if crawlable(lead):
                site = await crawl(
                    lead.website, cache=ports.sites, fetcher=fetcher, robots=Robots(fetcher), delay=0, site_crawler=crawl_site
                )  # fmt: skip
                statuses[lead.website] = site.site.status
                merged = await merge(search, lead.id, ports, crawl_failed=site.site.status == "error")
                await store_task(session, org_id, search.id, lead.id, "merge", merged)
                tally.merged(merged)
            if (await ports.leads.get(search.id, lead.id)).emails:
                enriched = await enrich(search, lead.id, ports)
                await store_task(session, org_id, search.id, lead.id, "enrich", enriched)
                tally.enriched(enriched)
            await session.commit()
        tally.crawled(statuses)

        # What the handler folds from Postgres is what the local runner kept in memory.
        assert await repo.tally(search.id) == tally
        await repo.enter(search.id, "finalizing")
        result = await finalize(search, the_plan, await repo.tally(search.id), ports)
        await repo.finish(search.id, "done", {"leads": len(result.leads)}, leads=len(result.leads))
        await session.commit()

        created_at = (await session.get(models.Search, search.id)).created_at
        types = (await session.execute(
            select(models.SearchEvent.type).where(models.SearchEvent.search_id == search.id).order_by(models.SearchEvent.seq)
        )).scalars().all()  # fmt: skip
    await fetcher.aclose()

    assert [lead.name for lead in result.leads] == [lead.name for lead in expected.leads] and len(result.leads) == 3
    for stored, local in zip(result.leads, expected.leads):
        assert stored.id == ids.lead_id(search.id, ids.place_key("overture", local.id), created_at)
        assert stored.confidence == pytest.approx(local.confidence)
        assert stored == local.model_copy(update={"id": stored.id, "confidence": stored.confidence})
    assert result.model_dump(exclude={"leads"}) == expected.model_dump(exclude={"leads"})
    assert (result.verified, result.crawl_statuses) == (3, {"ok": 1, "error": 1})
    # plan, resolve (twice) and finalize emitted; the per-lead stages emit nothing.
    assert types == [
        "search.started", "plan.region", "stage.started", "plan.categories", "plan.sources",
        "discover.completed", "discover.completed", "search.finished",
    ]  # fmt: skip
    assert published == list(range(1, 9))
