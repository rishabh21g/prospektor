"""Google Places in a search: who may run it, how its records join resolution, how every value is tagged.

Nothing here needs Postgres, Redis or the network. Google is `google_fakes.FakeGoogle`.
"""

import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from google_fakes import KEY, LEEDS, FakeGoogle, connector, grid
from lake_fixtures import RELEASE, SYDNEY, overture_row, record, write_overture_release

from prospektor.core.crypto import DecryptError, KeyRing, generate_key
from prospektor.core.dedupe import dedupe
from prospektor.core.models import Lead, Region, SourceRecord, borrowed
from prospektor.interfaces.api_v2 import estimates
from prospektor.interfaces.api_v2.schemas.searches import SearchParams
from prospektor.lake.places import LakePlaces
from prospektor.pipeline.models import Plan, Search
from prospektor.pipeline.stages.discover import Page, discover, query_of
from prospektor.resolution.lead import to_lead
from prospektor.resolution.resolve import resolve
from prospektor.sources import acknowledgements
from prospektor.sources.base import PlaceQuery
from prospektor.sources.bulk.overture import OvertureConnector
from prospektor.sources.credentials import hint_of, open_key, seal_key
from prospektor.sources.enablement import OrgSourceState, month_room, refusal, search_cap
from prospektor.sources.errors import SourceError
from prospektor.sources.live.google_places import GooglePlacesConnector
from prospektor.sources.registry import DISABLED_ENV, catalogue
from prospektor.storage.leads import MissingConnection, PgLeads, key_scope
from prospektor.workers import graph
from prospektor.workers.discover import live_sources

anyio = pytest.mark.asyncio

SPEC = GooglePlacesConnector.spec
VERSION = "google-places-2026-10"
READY = OrgSourceState(
    enabled=True, acknowledgement_version=VERSION, connection_id="conn_1", connection_status="active",
    settings={"max_calls_per_search": 50},
)  # fmt: skip


def changed(**fields) -> OrgSourceState:
    return OrgSourceState(**(READY.__dict__ | fields))


def google(record_id: str, name: str, **fields):
    """A Google record as the connector makes one: org-scoped, no release, no confidence of its own."""
    return record("google_places", record_id, name, data_scope="org", confidence=None, release=RELEASE, **fields).model_copy(
        update={"release": None}
    )


# Who may run it


def test_it_runs_only_with_an_acknowledgement_a_key_a_name_and_a_cap():
    assert refusal(SPEC, READY, available=True, named=True) is None
    assert refusal(SPEC, READY, available=False, named=True) == "unavailable"
    assert refusal(SPEC, OrgSourceState(), available=True, named=True) == "not_enabled"  # off by default
    assert refusal(SPEC, changed(enabled=False), available=True, named=True) == "not_enabled"
    assert refusal(SPEC, changed(acknowledgement_version=None), available=True, named=True) == "not_acknowledged"
    assert refusal(SPEC, changed(connection_id=None), available=True, named=True) == "no_connection"
    assert refusal(SPEC, changed(connection_status="needs_reauth"), available=True, named=True) == "no_connection"
    assert refusal(SPEC, READY, available=True, named=False) == "not_named"  # never implied by a search
    assert refusal(SPEC, changed(settings={}), available=True, named=True) == "no_cap"
    assert refusal(SPEC, changed(settings={}), available=True, named=True, budget={"max_usd": 1.5}) is None


def test_an_acknowledgement_of_an_older_text_no_longer_counts():
    assert refusal(SPEC, changed(acknowledgement_version="google-places-2025-01"), available=True, named=True) == "not_acknowledged"


def test_a_search_can_lower_the_organisations_cap_and_never_raise_it():
    assert search_cap(READY, {"max_calls": 10}) == (10, None)
    assert search_cap(READY, {"max_calls": 500, "max_usd": 2}) == (50, Decimal("2"))
    assert search_cap(changed(settings={"max_usd_per_search": 0.5}), None) == (None, Decimal("0.5"))
    assert search_cap(changed(settings={"max_calls_per_search": True}), None) == (None, None)  # not a number


MONTHLY = {"max_calls_per_search": 50, "max_calls_per_month": 100}


def test_the_months_cap_refuses_a_search_once_it_is_reached():
    capped = changed(settings=MONTHLY)
    assert (month_room(capped, 0), month_room(capped, 96), month_room(capped, 250)) == (100, 4, 0)
    assert month_room(READY, 10_000) is None  # no monthly cap set
    assert refusal(SPEC, capped, available=True, named=True, month_calls=99) is None
    assert refusal(SPEC, capped, available=True, named=True, month_calls=100) == "month_cap"
    # A monthly cap alone is not the cap a search needs.
    assert refusal(SPEC, changed(settings={"max_calls_per_month": 100}), available=True, named=True) == "no_cap"


def test_it_ships_switched_on_with_an_unreviewed_statement_and_the_kill_switch_turns_it_off(monkeypatch):
    monkeypatch.delenv(DISABLED_ENV, raising=False)
    assert catalogue().enabled("google_places")
    assert acknowledgements.GOOGLE_PLACES.reviewed is False
    monkeypatch.setenv(DISABLED_ENV, "foursquare_api,prospeo,google_places")
    assert not catalogue().enabled("google_places")


# The statement


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("**", "").replace("> ", "").replace(">", "")).strip()


def test_the_statement_is_versioned_and_whole():
    statement = acknowledgements.text_of(SPEC.acknowledgement)
    assert statement is acknowledgements.GOOGLE_PLACES and statement.version == VERSION
    for paragraph in (*statement.paragraphs, statement.statement):
        assert _plain(paragraph) in _plain(statement.text), paragraph[:60]
    # What it must not soften: the breach is named, and whose it is.
    assert "That is not permitted by those terms." in statement.text
    assert "the breach is yours" in statement.text
    assert statement.text.endswith(statement.statement)
    assert acknowledgements.text_of(None) is None and acknowledgements.text_of("unknown") is None


# The key


def test_a_key_is_sealed_to_its_own_connection_and_only_its_last_characters_are_shown():
    ring = KeyRing.parse(f"k1:{generate_key()}")
    sealed = seal_key(ring, "conn_1", "org_a", "google_places", KEY)
    assert KEY.encode() not in sealed.blob

    class Row:
        id, org_id, provider = "conn_1", "org_a", "google_places"
        credentials_key_id, credentials_enc, access_expires_at = sealed.key_id, sealed.blob, None

    assert open_key(ring, Row) == KEY

    class Another(Row):
        org_id = "org_b"  # the same ciphertext copied to another organisation's row

    with pytest.raises(DecryptError):
        open_key(ring, Another)
    assert hint_of(KEY) == KEY[-4:] and hint_of("short") == ""


# Resolution


def test_a_business_only_google_knows_becomes_a_lead_that_is_all_googles():
    [resolved] = resolve([google("ChIJ1", "Hidden Dental", phones=("+61290001111",), websites=("https://hidden.example",))])
    lead = to_lead(resolved)

    assert (lead.source, lead.id, lead.name) == ("google_places", "ChIJ1", "Hidden Dental")
    assert [(r.source, r.org_scoped, r.via_source) for r in lead.records] == [("google_places", True, None)]
    assert [phone.source for phone in lead.phones] == ["google_places"] and lead.website_source == "google_places"
    assert borrowed(lead)


def test_google_adds_values_to_a_business_an_open_source_describes_and_never_its_core_fields():
    open_record = record("overture", "ov-1", "Smile Dental", phones=("+61290002222",))
    from_google = google(
        "ChIJ2", "Smile Dental Sydney CBD", phones=("+61290002222", "+61290003333"), websites=("https://smile.example",)
    )
    [resolved] = resolve([open_record, from_google])
    lead = to_lead(resolved)

    # The open source names and places the business, though Google ranks above it for values.
    assert (lead.source, lead.id, lead.name) == ("overture", "ov-1", "Smile Dental")
    assert {r.source: (r.org_scoped, r.via_source) for r in lead.records} == {
        "overture": (False, None), "google_places": (True, None),
    }  # fmt: skip
    # A value both supplied is the open source's, so a purge leaves it; what only Google has is Google's.
    assert {phone.value: phone.source for phone in lead.phones} == {
        "+61290002222": "overture", "+61290003333": "google_places",
    }  # fmt: skip
    assert (lead.website, lead.website_source) == ("https://smile.example", "google_places")
    assert not borrowed(lead)


def test_an_open_sources_website_comes_before_one_only_google_has():
    open_record = record("overture", "ov-1", "Smile Dental", phones=("+61290002222",), websites=("https://smile-open.example",))
    from_google = google("ChIJ2", "Smile Dental", phones=("+61290002222",), websites=("https://smile-google.example",))
    lead = to_lead(resolve([open_record, from_google])[0])
    assert (lead.website, lead.website_source) == ("https://smile-open.example", "overture")


def test_an_open_record_found_only_through_google_is_tagged_with_it():
    """A place of another category that Google says matches the search: it is in the result because of Google."""
    companion = record("overture", "ov-9", "City Health Rooms", phones=("+61290004444",), categories=("health_care",))
    from_google = google("ChIJ3", "City Health Rooms Dental", phones=("+61290004444",))
    [resolved] = resolve([from_google], [companion])
    lead = to_lead(resolved)

    assert lead.source == "overture" and lead.name == "City Health Rooms"
    assert {r.source: r.via_source for r in lead.records} == {"overture": "google_places", "google_places": None}
    assert borrowed(lead)  # nothing of it survives a purge of Google


def test_v1s_dedupe_keeps_an_open_lead_in_front_of_a_google_one():
    ours = Lead(id="ov-1", name="Smile Dental", lat=-33.87, lng=151.21, confidence=0.6, source="overture",
                records=[SourceRecord(source="overture", record_id="ov-1")])  # fmt: skip
    theirs = Lead(id="ChIJ2", name="Smile Dental", lat=-33.87, lng=151.21, confidence=0.9, source="google_places",
                  website="https://smile.example", website_source="google_places",
                  records=[SourceRecord(source="google_places", record_id="ChIJ2", org_scoped=True)])  # fmt: skip
    [merged] = dedupe([theirs, ours])
    assert (merged.source, merged.id) == ("overture", "ov-1")
    assert (merged.website, merged.website_source) == ("https://smile.example", "google_places")
    assert [record.source for record in merged.records] == ["overture", "google_places"]


# Nothing shared


def _files(root: Path) -> dict[str, int]:
    return {str(path.relative_to(root)): path.stat().st_size for path in sorted(root.rglob("*")) if path.is_file()}


def test_google_records_join_the_lakes_resolution_and_nothing_of_them_is_written(tmp_path, monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", RELEASE)  # no catalogue is asked
    rows = [
        overture_row("ov-01", "Coastline Dental Care", lat=-33.8915, lng=151.2767, phones=["(02) 5550 1234"]),
        overture_row("ov-02", "Westside Smiles", lat=-33.815, lng=151.00, phones=["+61 2 9000 0003"]),
    ]
    lake = LakePlaces.local(tmp_path / "home", OvertureConnector(location=write_overture_release(tmp_path / "upstream", rows)))
    release = lake.release()
    lake.candidates(SYDNEY, release, ["dental_clinic"], 0.6)  # the region is extracted now, not by the call below
    before = _files(tmp_path)

    extra = google("ChIJ-secret-place", "Zzyzx Hidden Dental", lat=-33.80, lng=151.30, phones=("+61290005555",))
    leads = lake.candidates(SYDNEY, release, ["dental_clinic"], 0.6, [extra])

    assert [lead.id for lead in leads if lead.source == "google_places"] == ["ChIJ-secret-place"]
    assert len(leads) == len(lake.candidates(SYDNEY, release, ["dental_clinic"], 0.6)) + 1
    assert _files(tmp_path) == before  # the lake, the region files and the release note: all as they were
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert b"Zzyzx" not in path.read_bytes() and b"ChIJ-secret-place" not in path.read_bytes(), path


# Storage rows


class _NoDatabase:
    """`PgLeads` builds its rows before it sends them: nothing is executed here."""


def _rows(lead: Lead, **connections: str):
    store = PgLeads(_NoDatabase(), "org_a", releases={"overture": RELEASE}, connections=connections)
    return store._rows(lead, 0, "srch_1", datetime(2026, 10, 8, tzinfo=UTC))


def _mixed_lead() -> Lead:
    open_record = record("overture", "ov-1", "Smile Dental", phones=("+61290002222",))
    from_google = google("ChIJ2", "Smile Dental", phones=("+61290002222", "+61290003333"), websites=("https://smile.example",))
    return to_lead(resolve([open_record, from_google])[0])


def test_every_google_value_is_stored_under_the_orgs_connection_and_scope():
    lead_row, contacts, sources = _rows(_mixed_lead(), google_places="conn_1")

    assert lead_row["core_source"] == "overture"
    assert {(s["source"], s["key_scope"], s["connection_id"]) for s in sources} == {
        ("overture", "platform", None), ("google_places", "customer", "conn_1"),
    }  # fmt: skip
    tagged = {(c["kind"], c["value"]): (c["source"], c["key_scope"], c["connection_id"]) for c in contacts}
    assert tagged == {
        ("website", "https://smile.example"): ("google_places", "customer", "conn_1"),
        ("phone", "+61290002222"): ("overture", "platform", None),
        ("phone", "+61290003333"): ("google_places", "customer", "conn_1"),
    }
    assert key_scope("google_places") == "customer" and key_scope("site_crawl") == "platform"


def test_a_google_value_is_never_stored_without_its_connection():
    with pytest.raises(MissingConnection):
        _rows(_mixed_lead())


def test_a_lead_from_v1s_extract_is_still_one_record_of_its_own_source():
    plain = Lead(id="ov-1", name="Plain", lat=1.0, lng=2.0, website="https://plain.example")
    _, contacts, sources = _rows(plain)
    assert [(s["source"], s["source_record_id"], s["via_source"]) for s in sources] == [("overture", "ov-1", None)]
    assert [(c["kind"], c["source"], c["connection_id"]) for c in contacts] == [("website", "overture", None)]


# One page per task

PLAN = Plan(region=Region(name="Leeds", lat=53.80, lng=-1.54, bbox=LEEDS), categories=["dental_clinic"], releases={"overture": RELEASE})
ASKED = Search(id="srch_1", category="dentist", region="Leeds", sources=["google_places"])


async def _page(fake: FakeGoogle, previous: Page | None = None, *, search: Search = ASKED, state=READY) -> Page:
    return await discover(
        search, PLAN, connector(), org_id="org_a", state=state, credential=KEY, previous=previous, http=fake.client()
    )


@anyio
async def test_pages_are_fetched_one_at_a_time_each_from_the_token_of_the_one_before():
    fake = FakeGoogle(grid(45, LEEDS))
    pages, page = [], None
    while page is None or page.resume_token:
        page = await _page(fake, page)
        pages.append(page)

    assert [len(p.records) for p in pages] == [20, 20, 5]
    assert all(p.connection_id == "conn_1" and p.source == "google_places" for p in pages)
    assert [p.calls for p in pages] == sorted(p.calls for p in pages) and pages[-1].calls == len(fake.requests)
    assert pages[-1].usd == Decimal("0.105") and not any(p.stopped for p in pages)
    # What is stored on the task row reads back as the same page.
    assert Page.model_validate(pages[0].model_dump(mode="json")).records == pages[0].records


@anyio
async def test_the_cap_holds_across_pages_and_ends_the_source_without_an_error():
    fake = FakeGoogle(grid(45, LEEDS))
    capped = ASKED.model_copy(update={"source_budgets": {"google_places": {"max_calls": 4}}})
    first = await _page(fake, search=capped)  # three probe pages, then the first paid page
    assert (first.calls, len(first.records), first.stopped) == (4, 20, None)
    second = await _page(fake, first, search=capped)
    assert second.records == [] and second.resume_token is None and "cap" in second.stopped
    assert len(fake.requests) == 4  # the request that would have crossed the cap was never sent


@anyio
async def test_the_months_cap_ends_the_source_at_the_request_that_would_cross_it():
    fake = FakeGoogle(grid(45, LEEDS))
    capped = changed(settings=MONTHLY)

    async def page(previous: Page | None, used: int) -> Page:
        return await discover(
            ASKED, PLAN, connector(), org_id="org_a", state=capped, credential=KEY, previous=previous,
            http=fake.client(), month_calls=used,
        )  # fmt: skip

    first = await page(None, 96)  # four requests are left this month: three probe pages and one paid page
    assert (first.calls, len(first.records), first.stopped) == (4, 20, None)
    second = await page(first, 100)
    assert second.records == [] and second.resume_token is None and "month" in second.stopped
    assert len(fake.requests) == 4
    # With room to spare the search's own cap is the one that speaks.
    roomy = await page(None, 0)
    assert roomy.stopped is None and roomy.calls == 4


# The estimate

WANTED = SearchParams(category="dentist", region="Leeds", sources=["google_places"])
QUERY = PlaceQuery(bbox=LEEDS, category_ids=["dental_clinic"], expected_places=200)


def _line(state=READY, params: SearchParams = WANTED, *, available: bool = True, month_calls: int = 0):
    return estimates.provider_line(connector(), params, QUERY, state, available=available, month_calls=month_calls)


def test_an_estimate_names_what_the_search_may_ask_of_the_orgs_key():
    # 200 expected places are 10 paid pages: 20 to 60 requests with the probe, $0.35 to $1.05.
    line, warning = _line()
    assert (line.source, line.key_owner, line.calls, line.est_cost_usd) == ("google_places", "customer", 50, 1.05)
    assert warning is None
    free = _line(changed(settings={"max_calls_per_search": 500}))[0]
    assert (free.calls, free.est_cost_usd) == (60, 1.05)


def test_an_estimate_is_cut_to_the_caps_and_says_when_one_would_end_the_source_early():
    budget = {"google_places": {"max_calls": 10, "max_usd": 0.5}}
    line, warning = _line(params=SearchParams(**WANTED.model_dump(exclude={"source_budgets"}), source_budgets=budget))
    assert (line.calls, line.est_cost_usd) == (10, 0.5) and "10 requests" in warning
    monthly, warning = _line(changed(settings=MONTHLY), month_calls=95)
    assert monthly.calls == 5 and "5 requests" in warning


def test_an_estimate_for_a_source_that_would_not_run_says_why_and_counts_nothing():
    assert _line(changed(acknowledgement_version=None)) == (None, "`google_places` would not be used: an organisation owner has not accepted its current terms statement.")  # fmt: skip
    assert _line(available=False)[0] is None and "switched off" in _line(available=False)[1]
    assert _line(changed(settings=MONTHLY), month_calls=100)[0] is None


@anyio
async def test_a_refused_key_ends_the_source_and_flags_the_connection():
    fake = FakeGoogle(grid(5, LEEDS), key="another-key")
    page = await _page(fake)
    assert page.rejected and page.records == [] and page.resume_token is None
    assert KEY not in page.stopped and len(fake.requests) == 1


@anyio
async def test_a_failure_worth_retrying_is_left_to_the_task_protocol():
    fake = FakeGoogle(grid(5, LEEDS), fail_next=[httpx.Response(503, json={"error": {"status": "UNAVAILABLE"}})])
    with pytest.raises(SourceError):
        await _page(fake)


def test_a_radius_search_asks_for_its_circle():
    area = Region(name="x", lat=53.8, lng=-1.54, bbox=LEEDS, radius_km=2.0)
    asked = query_of(ASKED, PLAN.model_copy(update={"region": area}))
    assert (asked.center, asked.radius_km) == ((53.8, -1.54), 2.0)
    assert query_of(ASKED, PLAN).center is None


# The stage graph


def test_live_pages_run_between_plan_and_resolve(monkeypatch):
    monkeypatch.setenv(DISABLED_ENV, "")
    known = catalogue()
    live = live_sources(ASKED.model_copy(update={"sources": ["overture", "google_places", "nonsense"]}), known)
    assert live == ["google_places"] and live_sources(Search(category="x", region="y"), known) == []

    [first] = graph.after_plan("srch_1", live)
    assert (first.stage, first.lead_id) == ("discover:google_places:0", "")
    assert [task.stage for task in graph.after_plan("srch_1")] == ["resolve"]
    assert [t.stage for t in graph.after_discover("srch_1", live, "google_places", 0, more=True)] == ["discover:google_places:1"]
    assert [t.stage for t in graph.after_discover("srch_1", live, "google_places", 7, more=False)] == ["resolve"]
    # A second live source would run after the first's last page.
    two = ["google_places", "foursquare_api"]
    assert [t.stage for t in graph.after_discover("srch_1", two, "google_places", 3, more=False)] == ["discover:foursquare_api:0"]


def test_a_live_source_that_fails_for_good_never_fails_the_search():
    from prospektor.storage.protocol import TaskKey

    failed = TaskKey(search_id="srch_1", stage="discover:google_places:2", org_id="org_a", queue="search")
    assert [task.stage for task in graph.failure_successors(failed)] == ["resolve"]
