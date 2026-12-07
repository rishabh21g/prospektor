"""The connector framework: declarations, registry, budgets, resume tokens, and each bulk connector's contract."""

import io
import json
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal

import duckdb
import httpx
import pytest
from lake_fixtures import FakeBulkConnector, overture_row, spec, write_overture_release

from prospektor.core.models import BBox
from prospektor.sources import resume
from prospektor.sources.base import (
    BulkConnector,
    CallContext,
    CostEstimate,
    Country,
    DiscoveryPage,
    Dropped,
    ExtractStats,
    PlaceQuery,
    standard_reasons,
)
from prospektor.sources.budget import Budget, smaller_cap
from prospektor.sources.bulk.alltheplaces import AllThePlacesConnector
from prospektor.sources.bulk.foursquare_os import TOKEN_ENV, FoursquareOsConnector
from prospektor.sources.bulk.overture import OvertureConnector
from prospektor.sources.errors import OrgScopedData, SourceBudgetExceeded, SourceError, SourceRejected
from prospektor.sources.record import require_shared
from prospektor.sources.registry import DISABLED_ENV, InvalidConnector, Registry, default_registry
from prospektor.sources.spec import SOURCE_NAMES, Capability, CostModel, CredentialSpec, RateLimit, spec_problems

E164 = re.compile(r"\+[1-9]\d{6,14}")
SYDNEY = BBox(west=151.0, south=-34.0, east=151.4, north=-33.7)


# Declarations and the registry


def test_the_built_connectors_register_under_the_briefs_names():
    registry = default_registry()
    assert registry.names() == ["alltheplaces", "foursquare_os", "overture"]
    assert set(registry.names()) <= SOURCE_NAMES
    assert [c.spec.name for c in registry.with_capability(Capability.DISCOVER)] == registry.names()
    assert all(isinstance(connector, BulkConnector) for connector in registry.bulk())


def test_only_the_unverified_connectors_say_so():
    registry = default_registry()
    assert {name: registry.get(name).spec.verified for name in registry.names()} == {
        "overture": True,
        "foursquare_os": False,
        "alltheplaces": False,
    }


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"name": "yelp"}, "not a source name"),
        ({"capabilities": frozenset()}, "no capability"),
        ({"data_scope": "org"}, "bulk source feeds the shared lake"),
        ({"credential": CredentialSpec(scope="org", provider="google")}, "org-scoped"),
        ({"credential": CredentialSpec(scope="platform", env_var="FSQ_TOKEN")}, "PROSPEKTOR_"),
        ({"cost": CostModel(unit="request", billed_to="org")}, "bills the org"),
        ({"rate_limit": RateLimit(requests_per_second=1, concurrency=1, bucket="platform")}, "no rate limit"),
    ],
)
def test_a_declaration_that_contradicts_itself_is_refused(changes, problem):
    bad = spec("overture").model_copy(update=changes)
    assert any(problem in found for found in spec_problems(bad))
    connector = FakeBulkConnector("overture", [])
    connector.spec = bad
    with pytest.raises(InvalidConnector):
        Registry().register(connector)


def test_a_connector_missing_a_method_its_kind_needs_is_refused():
    class NoRecords:
        spec = spec("overture")

        def list_releases(self): ...

        def validate(self, stats, previous): ...

    with pytest.raises(InvalidConnector, match=r"no records\(\) method"):
        Registry().register(NoRecords())


def test_a_live_connector_needs_the_methods_its_capabilities_name():
    live = spec("google_places").model_copy(
        update={
            "kind": "live",
            "data_scope": "org",
            "credential": CredentialSpec(scope="org", provider="google_places"),
        }
    )
    assert spec_problems(live) == []

    class Half:
        spec = live

        def search(self, query, ctx, resume_token=None): ...

    with pytest.raises(InvalidConnector, match="estimate"):
        Registry().register(Half())


def test_the_kill_switch_takes_a_source_out_of_every_lookup(monkeypatch):
    registry = default_registry()
    monkeypatch.setenv(DISABLED_ENV, "alltheplaces, foursquare_os")
    assert [c.spec.name for c in registry.bulk()] == ["overture"]
    assert not registry.enabled("alltheplaces")
    assert registry.get("alltheplaces").spec.name == "alltheplaces"  # still listed for the dashboard


def test_a_name_registers_once():
    registry = Registry()
    registry.register(FakeBulkConnector("overture", []))
    with pytest.raises(InvalidConnector, match="already registered"):
        registry.register(FakeBulkConnector("overture", []))


# Data scope


def test_a_shared_writer_raises_on_org_scoped_data():
    require_shared("shared", "the places lake")
    with pytest.raises(OrgScopedData, match="site_cache"):
        require_shared("org", "site_cache")


# Budgets


def test_a_budget_stops_before_the_call_that_would_cross_it():
    budget = Budget("google_places", max_calls=2, max_usd=Decimal("0.10"))
    budget.spend(usd=Decimal("0.04"))
    budget.spend(usd=Decimal("0.04"))
    with pytest.raises(SourceBudgetExceeded):
        budget.spend(usd=Decimal("0.01"))
    assert (budget.calls, budget.usd) == (2, Decimal("0.08"))


def test_spend_is_capped_as_well_as_calls():
    budget = Budget("google_places", max_usd=Decimal("0.05"))
    budget.spend(usd=Decimal("0.05"))
    with pytest.raises(SourceBudgetExceeded):
        budget.spend(usd=Decimal("0.01"))


def test_a_search_can_lower_the_orgs_cap_and_never_raise_it():
    assert smaller_cap((100, None), (20, Decimal(1))) == (20, Decimal(1))
    assert smaller_cap((10, Decimal(1)), (20, Decimal(5))) == (10, Decimal(1))
    assert smaller_cap((None, None), (None, None)) == (None, None)
    assert not Budget("apollo").capped and Budget("apollo", max_calls=1).capped


def test_concurrent_spends_never_exceed_the_cap():
    budget = Budget("google_places", max_calls=50)
    start = threading.Barrier(16)

    def spend_many() -> int:
        start.wait()
        made = 0
        for _ in range(20):
            try:
                budget.spend()
                made += 1
            except SourceBudgetExceeded:
                pass
        return made

    with ThreadPoolExecutor(16) as pool:
        made = sum(pool.map(lambda _: spend_many(), range(16)))
    assert made == budget.calls == 50


# Resume tokens


def test_a_resume_token_round_trips_and_is_opaque():
    token = resume.encode_token({"page": 3, "seen": ["a", "b"]})
    assert resume.decode_token(token) == {"page": 3, "seen": ["a", "b"]}
    assert "page" not in token


def test_a_resume_token_never_carries_a_credential():
    with pytest.raises(ValueError, match="credential"):
        resume.encode_token({"api_key": "secret"})


def test_a_damaged_token_is_a_source_error_not_worth_a_retry():
    with pytest.raises(SourceError) as error:
        resume.decode_token("not a token")
    assert error.value.retry is False


class PagedSource:
    """A live discovery source of five pages that bills one call per page."""

    spec = spec("google_places").model_copy(
        update={
            "kind": "live",
            "data_scope": "org",
            "credential": CredentialSpec(scope="org", provider="google_places"),
        }
    )

    def __init__(self) -> None:
        self.requests: list[int] = []

    async def check(self, credential: str) -> None:
        if credential != "good":
            raise SourceRejected("bad key")

    def estimate(self, query: PlaceQuery) -> CostEstimate:
        return CostEstimate(requests_min=1, requests_max=5)

    async def search(self, query, ctx, resume_token=None):
        if ctx.credential is None:
            raise SourceRejected("google_places needs the org's credential")
        page = resume.decode_token(resume_token)["next"] if resume_token else 0
        while page < 5:
            ctx.budget.spend()
            self.requests.append(page)
            page += 1
            yield DiscoveryPage(records=[], resume_token=resume.encode_token({"next": page}) if page < 5 else None)


def context(budget: Budget, credential: str | None = "good") -> CallContext:
    return CallContext(
        org_id="org_1",
        search_id="srch_1",
        budget=budget,
        deadline=datetime(2030, 1, 1, tzinfo=UTC),
        http=httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500))),
        credential=credential,
    )


QUERY = PlaceQuery(bbox=SYDNEY, category_ids=["dental_clinic"])


@pytest.mark.asyncio
async def test_discovery_resumes_after_the_last_stored_page_without_repeating_a_request():
    source = PagedSource()
    Registry().register(source)
    stored = None
    async for page in source.search(QUERY, context(Budget("google_places", max_calls=10))):
        stored = page.resume_token
        if len(source.requests) == 2:
            break  # the worker dies after storing page 2

    tokens = [page.resume_token async for page in source.search(QUERY, context(Budget("google_places")), stored)]

    assert source.requests == [0, 1, 2, 3, 4]
    assert tokens[-1] is None and all(tokens[:-1])


@pytest.mark.asyncio
async def test_discovery_keeps_what_it_returned_when_the_budget_runs_out():
    source = PagedSource()
    pages = []
    with pytest.raises(SourceBudgetExceeded):
        async for page in source.search(QUERY, context(Budget("google_places", max_calls=3))):
            pages.append(page)
    assert len(pages) == 3 and source.requests == [0, 1, 2]


@pytest.mark.asyncio
async def test_an_org_scoped_connector_refuses_to_run_without_a_credential():
    source = PagedSource()
    with pytest.raises(SourceRejected):
        async for _ in source.search(QUERY, context(Budget("google_places"), credential=None)):
            pass
    assert source.requests == []
    assert "good" not in repr(context(Budget("google_places")))


# Validation shared by bulk sources


def test_an_extract_is_refused_when_contact_coverage_or_categories_collapse():
    before = ExtractStats(rows=1000, with_website=800, with_phone=700, with_email=400, without_category=30)
    assert standard_reasons(before, None) == []
    assert standard_reasons(before.model_copy(update={"with_website": 760}), before) == []
    assert "with website" in standard_reasons(before.model_copy(update={"with_website": 600}), before)[0]
    assert "no canonical category" in standard_reasons(before.model_copy(update={"without_category": 200}), before)[0]
    assert standard_reasons(ExtractStats(), before) == ["the extract is empty"]


# The bulk connectors' contract


def check_contract(records, source: str, release: str) -> None:
    """What every emitted record must satisfy."""
    assert records
    for record in records:
        assert record.source == source and record.release == release and record.data_scope == "shared"
        assert record.name and len(record.address.country) == 2
        assert all(E164.fullmatch(phone.value) for phone in record.phones)
        assert all("://" in site.value for site in record.websites)
        assert all(email.value == email.value.lower() and email.kind for email in record.emails)
        for value in [*record.websites, *record.phones, *record.emails]:
            assert value.source == source and value.fetched_at == record.fetched_at
        assert record.category_ids == [] or record.source_categories


OVERTURE_ROWS = [
    overture_row(
        "ov-1",
        " Coastline Dental Care ",
        phones=["(02) 5550 1234", "not a number"],
        websites=["facebook.com/coastlinedental", "coastlinedentalcare.example"],
        emails=["Reception@CoastlineDentalCare.example", "you@example.com"],
        socials=["https://www.facebook.com/coastlinedental"],
        brand="Coastline Dental",
        brand_wikidata="Q1",
        datasets=["Foursquare", "Overture"],
    ),
    overture_row("ov-2", "No Country Dental", country=None),
    overture_row("ov-3", None),
    overture_row("ov-4", "Closed Dental", operating_status="permanently_closed", lat=-33.88),
    overture_row("ov-5", "Auckland Dental", country="NZ", lat=-36.85, lng=174.76, phones=["09 300 1234"]),
    overture_row("ov-6", "Uncategorised", hierarchy=None, basic_category=None, category=None, lat=-33.89),
]
CATALOG = {
    "latest": "2026-09-23.1",
    "links": [
        {"rel": "root", "href": "https://stac.overturemaps.org/catalog.json"},
        {"rel": "child", "href": "https://stac.overturemaps.org/2026-08-19.0/catalog.json"},
        {"rel": "child", "href": "https://stac.overturemaps.org/2026-09-23.1/catalog.json"},
        {"rel": "child", "href": "https://stac.overturemaps.org/2026-09-23.0/catalog.json"},
    ],
}


def overture_connector(tmp_path, catalog=CATALOG) -> OvertureConnector:
    location = write_overture_release(tmp_path / "upstream", OVERTURE_ROWS)
    return OvertureConnector(location=location, fetch_catalog=lambda: catalog)


def test_overture_lists_every_release_newest_first(tmp_path):
    releases = overture_connector(tmp_path).list_releases()
    assert [release.id for release in releases] == ["2026-09-23.1", "2026-09-23.0", "2026-08-19.0"]
    assert releases[0].published_on == date(2026, 9, 23)


def test_overture_does_not_guess_a_release_when_the_catalogue_fails(tmp_path):
    def down():
        raise httpx.ConnectError("catalog down")

    with pytest.raises(SourceError) as error:
        OvertureConnector(fetch_catalog=down).list_releases()
    assert error.value.retry
    with pytest.raises(SourceError):
        OvertureConnector(fetch_catalog=lambda: {"links": []}).list_releases()
    bad = {"latest": "x'; DROP TABLE places; --", "links": []}
    with pytest.raises(SourceError) as error:
        OvertureConnector(fetch_catalog=lambda: bad).list_releases()
    assert not error.value.retry


def test_overture_records_meet_the_contract(tmp_path):
    connector = overture_connector(tmp_path)
    release = connector.list_releases()[0]
    dropped = Dropped()
    records = list(connector.records(release, Country(code="AU"), tmp_path / "work", dropped))

    check_contract(records, "overture", "2026-09-23.1")
    assert [record.source_record_id for record in records] == ["ov-1", "ov-4", "ov-6"]
    assert (dropped.no_name, dropped.no_country) == (1, 0)  # other countries are filtered at the source
    first = records[0]
    assert first.name == "Coastline Dental Care" and first.fetched_at == date(2026, 9, 23)
    assert [phone.value for phone in first.phones] == ["+61255501234"]
    assert [site.value for site in first.websites] == ["http://facebook.com/coastlinedental", "http://coastlinedentalcare.example"]
    assert [(email.value, email.kind) for email in first.emails] == [("reception@coastlinedentalcare.example", "generic")]
    assert first.category_ids == ["health_care", "outpatient_care_facility", "dental_clinic"]
    assert (first.brand, first.brand_wikidata, first.upstreams) == ("Coastline Dental", "Q1", ["Foursquare", "Overture"])
    assert first.phones[0].upstream == "Foursquare" and first.source_confidence == 0.9
    assert records[1].operating_status == "permanently_closed" and first.operating_status == "unknown"
    assert records[2].category_ids == []


def test_overture_counts_rows_it_cannot_place(tmp_path):
    connector = overture_connector(tmp_path)
    dropped = Dropped()
    records = list(connector.records(connector.release("2026-09-23.1"), SYDNEY, tmp_path / "work", dropped))
    assert [record.source_record_id for record in records] == ["ov-1", "ov-4", "ov-6"]
    assert (dropped.no_name, dropped.no_country) == (1, 1)


def test_overture_reads_the_source_once_per_scope(tmp_path):
    connector = overture_connector(tmp_path)
    release = connector.release("2026-09-23.1")
    first = list(connector.records(release, Country(code="NZ"), tmp_path / "work", Dropped()))
    gone = OvertureConnector(location=str(tmp_path / "withdrawn.parquet"))
    withdrawn = gone.release("2026-09-23.1")
    again = list(gone.records(withdrawn, Country(code="NZ"), tmp_path / "work", Dropped()))
    assert [r.source_record_id for r in again] == [r.source_record_id for r in first] == ["ov-5"]
    with pytest.raises(SourceError):
        list(gone.records(withdrawn, Country(code="AU"), tmp_path / "work", Dropped()))


def test_an_upstream_schema_change_is_an_error_not_worth_a_retry(tmp_path):
    changed = tmp_path / "changed.parquet"
    duckdb.execute(f"COPY (SELECT 'a' AS id, 'b' AS name) TO '{changed}' (FORMAT parquet)")
    connector = OvertureConnector(location=str(changed))
    with pytest.raises(SourceError) as error:
        list(connector.records(connector.release("2026-09-23.1"), Country(code="AU"), tmp_path / "work", Dropped()))
    assert error.value.retry is False


FSQ_ROWS = [
    {
        "fsq_place_id": "fsq-open", "name": "Coastline Dental", "latitude": -33.8917, "longitude": 151.277,
        "address": "1 Hall St", "locality": "Bondi Beach", "region": "NSW", "postcode": "2026", "country": "AU",
        "date_refreshed": "2026-08-01", "date_closed": None, "tel": "(02) 5550 1234",
        "website": "https://www.facebook.com/coastlinedental", "email": "reception@coastlinedentalcare.example",
        "facebook_id": "12345", "instagram": "coastlinedental", "twitter": None,
        "fsq_category_ids": ["4bf58dd8d48988d178941735"], "fsq_category_labels": ["Health and Medicine > Dentist"],
        "unresolved_flags": None,
    },
    {
        "fsq_place_id": "fsq-closed", "name": "Old Dental", "latitude": -33.89, "longitude": 151.27,
        "address": None, "locality": "Bondi", "region": "NSW", "postcode": "2026", "country": "AU",
        "date_refreshed": "2024-01-10", "date_closed": "2025-03-02", "tel": None, "website": None, "email": None,
        "facebook_id": None, "instagram": None, "twitter": None, "fsq_category_ids": ["x"],
        "fsq_category_labels": ["Health and Medicine > Dentist", "Retail > Something Unmapped"],
        "unresolved_flags": None,
    },
    {
        "fsq_place_id": "fsq-chain", "name": "Specsavers Bondi", "latitude": None, "longitude": None,
        "address": "2 Hall St", "locality": "Bondi", "region": "NSW", "postcode": "2026", "country": "AU",
        "date_refreshed": "2026-07-01", "date_closed": None, "tel": "1300 000 000",
        "website": "specsavers.example", "email": None, "facebook_id": None, "instagram": None, "twitter": "specs",
        "fsq_category_ids": [], "fsq_category_labels": [], "unresolved_flags": ["closed"],
    },
    {
        "fsq_place_id": "fsq-nz", "name": "Kiwi Dental", "latitude": -36.85, "longitude": 174.76,
        "address": None, "locality": "Auckland", "region": None, "postcode": "1010", "country": "NZ",
        "date_refreshed": "2026-07-01", "date_closed": None, "tel": None, "website": None, "email": None,
        "facebook_id": None, "instagram": None, "twitter": None, "fsq_category_ids": [],
        "fsq_category_labels": [], "unresolved_flags": None,
    },
    {
        "fsq_place_id": "fsq-nameless", "name": None, "latitude": -33.9, "longitude": 151.2,
        "address": None, "locality": None, "region": None, "postcode": None, "country": "AU",
        "date_refreshed": None, "date_closed": None, "tel": None, "website": None, "email": None,
        "facebook_id": None, "instagram": None, "twitter": None, "fsq_category_ids": [],
        "fsq_category_labels": [], "unresolved_flags": None,
    },
]  # fmt: skip
FSQ_LISTING = [
    {"type": "directory", "path": "release/dt=2026-08-11"},
    {"type": "directory", "path": "release/dt=2026-09-15"},
    {"type": "file", "path": "release/README.md"},
]


def fsq_connector(tmp_path, **options) -> FoursquareOsConnector:
    """The documented columns as a local file, in the documented types (dates as dates)."""
    staged, path = tmp_path / "fsq.ndjson", tmp_path / "fsq.parquet"
    staged.write_text("\n".join(json.dumps(row) for row in FSQ_ROWS))
    duckdb.execute(
        f"""COPY (SELECT * REPLACE (CAST(date_refreshed AS DATE) AS date_refreshed, CAST(date_closed AS DATE) AS date_closed)
            FROM read_json('{staged}', format='newline_delimited',
                columns={{'fsq_place_id': 'VARCHAR', 'name': 'VARCHAR', 'latitude': 'DOUBLE', 'longitude': 'DOUBLE',
                'address': 'VARCHAR', 'locality': 'VARCHAR', 'region': 'VARCHAR', 'postcode': 'VARCHAR',
                'country': 'VARCHAR', 'date_refreshed': 'VARCHAR', 'date_closed': 'VARCHAR', 'tel': 'VARCHAR',
                'website': 'VARCHAR', 'email': 'VARCHAR', 'facebook_id': 'VARCHAR', 'instagram': 'VARCHAR',
                'twitter': 'VARCHAR', 'fsq_category_ids': 'VARCHAR[]', 'fsq_category_labels': 'VARCHAR[]',
                'unresolved_flags': 'VARCHAR[]'}})) TO '{path}' (FORMAT parquet)"""
    )
    return FoursquareOsConnector(location=str(path), fetch_listing=lambda: FSQ_LISTING, **options)


def test_foursquare_os_lists_releases_from_the_dated_folders(tmp_path):
    releases = fsq_connector(tmp_path).list_releases()
    assert [release.id for release in releases] == ["2026-09-15", "2026-08-11"]


def test_foursquare_os_records_meet_the_contract(tmp_path):
    connector = fsq_connector(tmp_path)
    release = connector.list_releases()[0]
    dropped = Dropped()
    records = {r.source_record_id: r for r in connector.records(release, Country(code="AU"), tmp_path / "w", dropped)}

    check_contract(list(records.values()), "foursquare_os", "2026-09-15")
    assert set(records) == {"fsq-open", "fsq-closed", "fsq-chain"} and dropped.no_name == 1
    opened, closed, chain = records["fsq-open"], records["fsq-closed"], records["fsq-chain"]
    assert [phone.value for phone in opened.phones] == ["+61255501234"]
    assert opened.category_ids == ["dental_clinic"] and opened.source_updated_on == date(2026, 8, 1)
    assert opened.socials == ["https://www.facebook.com/12345", "https://www.instagram.com/coastlinedental"]
    assert opened.operating_status == "open" and opened.source_confidence is None
    # Closed places are ingested, not dropped: a closure can override another source's stale "open".
    assert (closed.operating_status, closed.closed_on) == ("permanently_closed", date(2025, 3, 2))
    assert closed.source_categories == ["Health and Medicine > Dentist", "Retail > Something Unmapped"]
    assert (chain.lat, chain.geo_precision, chain.operating_status) == (None, "none", "unknown")
    assert [phone.value for phone in chain.phones] == ["+611300000000"]


def test_foursquare_os_needs_its_platform_token_to_read_the_real_source(tmp_path, monkeypatch):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    connector = FoursquareOsConnector(fetch_listing=lambda: FSQ_LISTING)
    with pytest.raises(SourceRejected, match=TOKEN_ENV):
        list(connector.records(connector.list_releases()[0], Country(code="AU"), tmp_path / "w", Dropped()))


def atp_feature(feature_id, spider, ref, lat=-33.87, lng=151.21, **tags) -> dict:
    geometry = None if lat is None else {"type": "Point", "coordinates": [lng, lat]}
    properties = {"@spider": spider, "ref": ref, "addr:country": "AU", "addr:postcode": "2000"} | tags
    return {"type": "Feature", "id": feature_id, "properties": properties, "geometry": geometry}


ATP_SPIDERS = {
    "specsavers_au": [
        atp_feature(
            "atp-1", "specsavers_au", "101", brand="Specsavers", branch="Bondi", name="Specsavers",
            **{"brand:wikidata": "Q2000610", "shop": "optician", "phone": "+61 2 5550 0001;+61 2 5550 0002",
               "email": "bondi@specsavers.example; ", "website": "https://specsavers.example/stores/bondi",
               "@source_uri": "https://specsavers.example/locator", "contact:facebook": "specsaversbondi",
               "addr:street": "Hall St", "addr:housenumber": "5", "addr:city": "Bondi"},
        ),
        atp_feature("atp-2", "specsavers_au", "102", lat=None, lng=None, brand="Specsavers", branch="Pyrmont"),
        atp_feature("atp-3", "specsavers_au", "103", brand="Specsavers", end_date="2026-01-31"),
        atp_feature("atp-4", "specsavers_au", "104", brand="Specsavers", end_date="yes"),
        atp_feature("atp-5", "specsavers_au", "105", lat=None, lng=None, brand="Specsavers", **{"addr:postcode": None}),
    ],
    "chilis_kw": [
        {"type": "Feature", "id": "atp-6", "properties": {"@spider": "chilis_kw", "ref": "1", "name": "Chili's",
                                                             "amenity": "restaurant"},
         "geometry": {"type": "Point", "coordinates": [47.97, 29.37]}},
    ],
    "nowhere": [{"type": "Feature", "id": "atp-7", "properties": {"@spider": "nowhere", "name": "X"}, "geometry": None}],
}  # fmt: skip
ATP_HISTORY = [
    {"run_id": "2017-12-14-02-01-04", "start_time": "2017-12-14T02:01:04Z"},
    {"run_id": "2026-09-19-13-32-18", "output_url": "https://data.example/runs/2026-09-19-13-32-18/output.zip"},
    {"run_id": "2026-09-26-13-32-25", "output_url": "https://data.example/runs/2026-09-26-13-32-25/output.zip"},
]


def atp_archive(one_line: bool = False) -> bytes:
    """The build archive as published: a FeatureCollection per spider, one feature per line with a trailing comma."""
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as bundle:
        for spider, features in ATP_SPIDERS.items():
            head = json.dumps({"type": "FeatureCollection", "dataset_attributes": {"@spider": spider}})[:-1]
            if one_line:
                text = json.dumps({"type": "FeatureCollection", "features": features})
            else:
                text = head + ', "features": [\n' + ",\n".join(json.dumps(f) for f in features) + "\n]}"
            bundle.writestr(f"output/{spider}.geojson", text)
    return body.getvalue()


def atp_connector(downloads: list[str], one_line: bool = False) -> AllThePlacesConnector:
    def download(url, target):
        downloads.append(url)
        target.write_bytes(atp_archive(one_line))

    return AllThePlacesConnector(fetch_history=lambda: ATP_HISTORY, download=download)


def test_alltheplaces_lists_finished_builds_newest_first():
    releases = atp_connector([]).list_releases()
    assert [release.id for release in releases] == ["2026-09-26-13-32-25", "2026-09-19-13-32-18"]
    assert releases[0].published_on == date(2026, 9, 26)


@pytest.mark.parametrize("one_line", [False, True])
def test_alltheplaces_records_meet_the_contract(tmp_path, one_line):
    downloads: list[str] = []
    connector = atp_connector(downloads, one_line)
    release = connector.list_releases()[0]
    dropped = Dropped()
    records = {r.source_record_id: r for r in connector.records(release, Country(code="AU"), tmp_path, dropped)}

    check_contract(list(records.values()), "alltheplaces", release.id)
    assert set(records) == {"atp-1", "atp-2", "atp-3", "atp-4"}
    assert dropped.no_name == 1  # neither a pin nor a postcode
    branch = records["atp-1"]
    assert [phone.value for phone in branch.phones] == ["+61255500001", "+61255500002"]
    assert [email.value for email in branch.emails] == ["bondi@specsavers.example"]
    assert branch.phones[0].page_url == "https://specsavers.example/locator"
    assert (branch.brand, branch.branch, branch.brand_wikidata) == ("Specsavers", "Bondi", "Q2000610")
    assert (branch.source_dataset, branch.source_ref) == ("specsavers_au", "101")
    assert branch.source_categories == ["shop=optician"] and branch.category_ids == ["eyewear_store"]
    assert (branch.address.street, branch.address.house_number) == ("Hall St", "5")
    unpinned = records["atp-2"]
    assert (unpinned.name, unpinned.lat, unpinned.geo_precision) == ("Specsavers Pyrmont", None, "postcode")
    assert (records["atp-3"].operating_status, records["atp-3"].closed_on) == ("permanently_closed", date(2026, 1, 31))
    assert (records["atp-4"].operating_status, records["atp-4"].closed_on) == ("permanently_closed", None)

    # The country comes from the spider's name when the feature gives none; the archive is fetched once.
    kuwait = list(connector.records(release, Country(code="KW"), tmp_path, Dropped()))
    assert [r.source_record_id for r in kuwait] == ["atp-6"] and kuwait[0].category_ids == ["restaurant"]
    assert connector.countries(release, tmp_path) == ["AU", "KW"] and connector.unplaced(release, tmp_path) == 1
    assert downloads == [release.location]


def test_alltheplaces_splits_the_archive_once_when_countries_are_read_together(tmp_path):
    downloads: list[str] = []
    connector = atp_connector(downloads)
    release = connector.list_releases()[0]
    start = threading.Barrier(4)

    def read(code: str) -> int:
        start.wait()
        return len(list(connector.records(release, Country(code=code), tmp_path, Dropped())))

    with ThreadPoolExecutor(4) as pool:
        counts = list(pool.map(read, ["AU", "KW", "AU", "KW"]))
    assert counts == [4, 1, 4, 1] and len(downloads) == 1


def test_alltheplaces_reads_a_bounding_box_across_countries(tmp_path):
    connector = atp_connector([])
    records = list(connector.records(connector.list_releases()[0], SYDNEY, tmp_path, Dropped()))
    assert sorted(r.source_record_id for r in records) == ["atp-1", "atp-3", "atp-4"]
