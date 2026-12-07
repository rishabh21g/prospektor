"""A search that names Google Places, through the worker handlers on a real Postgres.

Needs PROSPEKTOR_TEST_DATABASE_URL; skipped without it. Google is `google_fakes.FakeGoogle`: no
network and no real key.
"""

import secrets
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest
from google_fakes import KEY, FakeGoogle, connector, place
from lake_fixtures import RELEASE, record
from test_workers import engines, harness, in_memory_queue, org_id  # noqa: F401  (fixtures)

from prospektor.core import ids
from prospektor.core.crypto import KeyRing, generate_key
from prospektor.db import models
from prospektor.pipeline.models import Search
from prospektor.resolution.lead import to_lead
from prospektor.resolution.resolve import resolve
from prospektor.sources.credentials import seal_key
from prospektor.sources.live.google_places import HARVEST_MASK
from prospektor.sources.registry import DISABLED_ENV, default_registry
from prospektor.storage import org_sources

pytestmark = pytest.mark.asyncio

VERSION = "google-places-2026-10"
SYDNEY_CBD = dict(category="dental_clinic", region="-33.8688,151.2093", radius_km=5, sources=["google_places"])
AU = [
    {"longText": "Sydney", "shortText": "Sydney", "types": ["locality"]},
    {"longText": "2000", "shortText": "2000", "types": ["postal_code"]},
    {"longText": "Australia", "shortText": "AU", "types": ["country", "political"]},
]


class ResolvingPlaces:
    """The lake's part in a search, over records held in memory: bulk and live records resolved together."""

    source = "overture"

    def __init__(self, records):
        self.records = list(records)

    def release(self):
        return RELEASE

    def is_local(self, bbox, release):
        return True

    def vocabulary(self, bbox, release):
        return {"dental_clinic"}

    def candidates(self, bbox, release, categories, min_confidence, live=()):
        return [to_lead(lead) for lead in resolve([*self.records, *live]) if lead.confidence >= min_confidence]

    def place_postcodes(self, bbox, release):
        return {}


class World:
    """One open-source business, and Google knowing it and one more."""

    def __init__(self):
        self.tag = secrets.token_hex(4)
        self.ring = KeyRing.parse(f"k1:{generate_key()}")
        self.open_records = [
            record("overture", f"ov-{self.tag}", f"Harbour Dental {self.tag}", lat=-33.8690, lng=151.2090, phones=("+61290001111",))
        ]
        self.hidden_site = f"https://hidden-{self.tag}.com.au"
        self.google = FakeGoogle(
            [
                self.place(f"ChIJ{self.tag}known", -33.8690, 151.2090, f"Harbour Dental {self.tag}", "+61 2 9000 1111", None),
                self.place(f"ChIJ{self.tag}hidden", -33.8800, 151.2200, f"Hidden Dental {self.tag}", "+61 2 9000 2222", self.hidden_site),
            ]
        )

    def place(self, place_id, lat, lng, name, phone, site):
        made = place(place_id, lat, lng, name=name, internationalPhoneNumber=phone, addressComponents=AU)
        made["websiteUri"] = site
        return made

    def runtime(self) -> dict:
        registry = default_registry()
        registry.register(connector())
        return dict(sources=registry, key_ring=lambda: self.ring, source_http=self.google.client)

    async def connect(
        self, sessions, org: str, *, acknowledged: bool = True, cap: int | None = 50, monthly: int | None = None
    ) -> str:
        """The org's key, sealed, and its `org_sources` row. Returns the connection id."""
        connection_id = ids.new_id("conn")
        async with sessions() as session, session.begin():
            sealed = seal_key(self.ring, connection_id, org, "google_places", KEY)
            await org_sources.add_key(
                session, org, "google_places", connection_id, sealed, hint=KEY[-4:], label="Google Places", user_id=None
            )
            session.add(
                models.OrgSource(
                    org_id=org, source="google_places", enabled=True, connection_id=connection_id,
                    settings=({"max_calls_per_search": cap} if cap is not None else {})
                    | ({"max_calls_per_month": monthly} if monthly is not None else {}),
                    acknowledged_at=datetime.now(UTC) if acknowledged else None,
                    acknowledgement_version=VERSION if acknowledged else None,
                )  # fmt: skip
            )
        return connection_id


@pytest.fixture
def world(monkeypatch) -> World:
    monkeypatch.setenv(DISABLED_ENV, "")
    return World()


async def _events(h, search_id: str) -> list[tuple[str, dict]]:
    rows = await h.sql("SELECT type, data FROM search_events WHERE search_id = :s ORDER BY seq", s=search_id)
    return [(row.type, row.data) for row in rows]


async def test_a_search_with_a_customer_key_adds_what_the_open_sources_missed_and_tags_it(engines, org_id, world):  # noqa: F811
    sessions, _, _ = engines
    connection_id = await world.connect(sessions, org_id)
    h = harness(engines, ResolvingPlaces(world.open_records), **world.runtime())

    search_id = await h.run(org_id, Search(**SYDNEY_CBD))

    row = await h.search_row(search_id)
    assert (row.status, row.lead_count, row.sources) == ("done", 2, ["overture", "google_places"])
    leads = {lead.name: lead for lead in await h.leads(org_id, search_id)}
    assert set(leads) == {f"Harbour Dental {world.tag}", f"Hidden Dental {world.tag}"}
    hidden = leads[f"Hidden Dental {world.tag}"]
    assert hidden.source == "google_places" and hidden.website == world.hidden_site

    sources = await h.sql("SELECT source, key_scope, connection_id, via_source FROM lead_sources WHERE search_id = :s", s=search_id)
    assert sorted((s.source, s.key_scope, s.connection_id) for s in sources) == [
        ("google_places", "customer", connection_id), ("google_places", "customer", connection_id), ("overture", "platform", None),
    ]  # fmt: skip
    contacts = await h.sql("SELECT kind, value, source, key_scope, connection_id, via_source FROM lead_contacts WHERE search_id = :s", s=search_id)
    by_value = {c.value: c for c in contacts}
    # The number both know is the open source's; what only Google has is Google's, under the org's connection.
    assert (by_value["+61290001111"].source, by_value["+61290001111"].key_scope) == ("overture", "platform")
    assert (by_value["+61290002222"].source, by_value["+61290002222"].connection_id) == ("google_places", connection_id)
    assert (by_value[world.hidden_site].source, by_value[world.hidden_site].kind) == ("google_places", "website")
    # The site only Google supplied was crawled: what was read there is tagged as existing through Google.
    crawled = by_value[f"hello@hidden-{world.tag}.com.au"]
    assert (crawled.source, crawled.key_scope, crawled.via_source) == ("site_crawl", "platform", "google_places")

    # The pages waited on the org's own task rows and are gone once the leads hold them.
    pages = await h.sql("SELECT stage, state, result FROM search_tasks WHERE search_id = :s AND stage LIKE 'discover:%'", s=search_id)
    assert pages and all(page.state == "succeeded" and page.result is None for page in pages)
    found = dict(await _events(h, search_id))["discover.completed"]
    assert found["by_source"]["google_places"] == 2

    # Nothing of Google's is in a shared table: the crawled page is the site's own content, keyed by its URL.
    for table in ("site_cache", "geocode_cache", "verification_cache", "email_finder_cache", "source_snapshots"):
        leaked = await h.sql(f"SELECT count(*) AS n FROM {table} t WHERE t::text LIKE :id", id=f"%ChIJ{world.tag}%")
        assert leaked[0].n == 0, table
    assert all(request["key"] == KEY for request in world.google.requests)


async def test_without_the_owners_acknowledgement_google_is_never_called(engines, org_id, world):  # noqa: F811
    sessions, _, _ = engines
    await world.connect(sessions, org_id, acknowledged=False)
    h = harness(engines, ResolvingPlaces(world.open_records), **world.runtime())

    search_id = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))

    assert world.google.requests == []
    row = await h.search_row(search_id)
    assert (row.status, row.lead_count) == ("done", 1)
    skipped = [data for kind, data in await _events(h, search_id) if kind == "source.skipped"]
    assert [(event["source"], "owner" in event["reason"]) for event in skipped] == [("google_places", True)]
    tagged = await h.sql("SELECT count(*) AS n FROM lead_sources WHERE search_id = :s AND source = 'google_places'", s=search_id)
    assert tagged[0].n == 0


async def test_without_a_cap_google_is_never_called(engines, org_id, world):  # noqa: F811
    sessions, _, _ = engines
    await world.connect(sessions, org_id, cap=None)
    h = harness(engines, ResolvingPlaces(world.open_records), **world.runtime())
    search_id = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))
    assert world.google.requests == [] and (await h.search_row(search_id)).lead_count == 1


async def _month(h, org: str) -> tuple[int, Decimal]:
    rows = await h.sql(
        "SELECT coalesce(sum(value), 0) AS calls, coalesce(sum(est_cost_usd), 0) AS usd FROM usage_counters"
        " WHERE org_id = :o AND metric = 'provider_calls' AND source = 'google_places' AND key_owner = 'customer'",
        o=org,
    )
    return int(rows[0].calls), Decimal(rows[0].usd)


async def test_every_request_is_counted_for_the_month_and_the_months_cap_ends_google(engines, org_id, world):  # noqa: F811
    sessions, _, _ = engines
    await world.connect(sessions, org_id, monthly=3)
    h = harness(engines, ResolvingPlaces(world.open_records), **world.runtime())

    first = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))
    asked = len(world.google.requests)
    assert asked == 2 and await _month(h, org_id) == (2, Decimal("0.035"))  # one probe, one paid page
    assert (await h.search_row(first)).lead_count == 2

    second = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))  # one request is left: the probe, and no page
    assert len(world.google.requests) == 3 and (await _month(h, org_id))[0] == 3
    skipped = [data["reason"] for kind, data in await _events(h, second) if kind == "source.skipped"]
    assert skipped and "month" in skipped[0]

    third = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))  # the month is used up: Google is not asked
    assert len(world.google.requests) == 3 and (await h.search_row(third)).status == "done"


async def test_another_organisations_key_is_never_used(engines, org_id, world):  # noqa: F811
    """Org B has a key and an acknowledgement; the search is A's, which has neither."""
    sessions, _, _ = engines
    other = ids.new_id("org")
    async with sessions() as session, session.begin():
        session.add(models.Org(id=other, name="Other"))
    await world.connect(sessions, other)
    h = harness(engines, ResolvingPlaces(world.open_records), **world.runtime())
    search_id = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))
    assert world.google.requests == [] and (await h.search_row(search_id)).lead_count == 1


async def test_a_refused_key_ends_google_for_the_search_and_marks_the_connection(engines, org_id, world):  # noqa: F811
    sessions, _, _ = engines
    connection_id = await world.connect(sessions, org_id)
    world.google.key = "google-revoked-it"
    h = harness(engines, ResolvingPlaces(world.open_records), **world.runtime())

    search_id = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))

    assert len(world.google.requests) == 1  # not tried again
    assert ((await h.search_row(search_id)).status, (await h.search_row(search_id)).lead_count) == ("done", 1)
    held = await h.sql("SELECT status, last_error_code FROM connections WHERE id = :c", c=connection_id)
    assert (held[0].status, held[0].last_error_code) == ("needs_reauth", "source_rejected")


async def test_a_page_that_fails_once_is_asked_again_and_no_stored_page_is_paid_for_twice(engines, org_id, world):  # noqa: F811
    sessions, _, _ = engines
    await world.connect(sessions, org_id)
    h = harness(engines, ResolvingPlaces(world.open_records), **world.runtime())
    # The probe passes; the first paid request fails as a busy server would.
    world.google.fail_next = []
    original = world.google._answer
    failed: list[int] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.headers["X-Goog-FieldMask"] == HARVEST_MASK and not failed:
            failed.append(1)
            return httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})
        return original(request)

    world.google._answer = answer

    search_id = await h.run(org_id, Search(**SYDNEY_CBD, crawl=False))

    assert (await h.search_row(search_id)).lead_count == 2
    attempts = await h.sql("SELECT stage, attempts FROM search_tasks WHERE search_id = :s AND stage LIKE 'discover:%' ORDER BY stage", s=search_id)
    assert max(row.attempts for row in attempts) == 2
    assert len(world.google.harvests) == 1  # the failed request never reached the fake's log; the retry is the only paid one
