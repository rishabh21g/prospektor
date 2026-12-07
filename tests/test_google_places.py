"""The `google_places` connector against a fake Text Search. No network, no key."""

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from google_fakes import KEY, LEEDS, FakeGoogle, connector, context, grid, place, query

from prospektor.core.models import BBox
from prospektor.lake import writer
from prospektor.sources.errors import OrgScopedData, SourceBudgetExceeded, SourceError, SourceRejected
from prospektor.sources.live import google_places
from prospektor.sources.live.google_places import (
    HARVEST_MASK,
    PROBE_MASK,
    USD_PER_HARVEST_CALL,
    GooglePlacesConnector,
    passes,
)
from prospektor.sources.live.tiling import quadrants, side_m, splittable
from prospektor.sources.registry import catalogue, default_registry
from prospektor.sources.resume import decode_token
from prospektor.sources.spec import Capability, spec_problems

anyio = pytest.mark.asyncio

# A sparse town with a dense centre: the centre must be split three times before a tile holds under 60.
CENTRE = BBox(west=-1.553, south=53.795, east=-1.540, north=53.803)
TOWN = [*grid(40, LEEDS, "out"), *grid(400, CENTRE, "in")]


async def _all(google: FakeGoogle, ctx=None, **asked):
    pages = [page async for page in connector().search(query(**asked), ctx or context(google))]
    return pages, [record for page in pages for record in page.records]


def _rect(request: dict) -> tuple:
    rectangle = request["body"]["locationRestriction"]["rectangle"]
    return (rectangle["low"]["longitude"], rectangle["low"]["latitude"], rectangle["high"]["longitude"], rectangle["high"]["latitude"])


# The declaration


def test_the_masks_are_exactly_the_chapters_and_carry_no_atmosphere_field():
    assert PROBE_MASK == "places.id,places.name,places.attributions,nextPageToken"
    assert HARVEST_MASK.split(",") == [
        "places.id", "places.displayName", "places.formattedAddress", "places.addressComponents", "places.location",
        "places.primaryType", "places.types", "places.businessStatus",
        "places.internationalPhoneNumber", "places.websiteUri", "nextPageToken",
    ]  # fmt: skip
    for forbidden in ("review", "photo", "rating", "openingHours", "editorialSummary"):
        assert forbidden not in HARVEST_MASK + PROBE_MASK


def test_the_declaration_is_org_scoped_off_by_default_and_behind_the_acknowledgement():
    spec = GooglePlacesConnector.spec
    assert spec_problems(spec) == []
    assert (spec.kind, spec.data_scope, spec.default_enabled) == ("live", "org", False)
    assert spec.credential.scope == "org" and spec.credential.provider == "google_places"
    # The deployment may set its own key, used for an organisation that stored none.
    assert spec.credential.env_var == "PROSPEKTOR_GOOGLE_PLACES_API_KEY"
    assert spec.cost.billed_to == "org" and spec.acknowledgement == "google-places-2026-10"
    assert spec.licence.resale == "customer_risk" and spec.verified is False
    assert spec.capabilities == {Capability.DISCOVER}


def test_it_is_in_the_catalogue_and_not_among_the_sources_the_lake_ingests():
    assert "google_places" in catalogue().names()
    assert "google_places" not in default_registry().names()
    assert all(bulk.spec.name != "google_places" for bulk in catalogue().bulk())


def test_no_environment_variable_can_supply_a_key():
    source = open(google_places.__file__, encoding="utf-8").read()
    assert "os.environ" not in source and "getenv" not in source


# Tiling


def test_a_tile_is_quartered_until_it_is_too_small_or_too_deep():
    whole = (LEEDS.west, LEEDS.south, LEEDS.east, LEEDS.north, 0)
    quarters = quadrants(whole)
    assert len(quarters) == 4 and {quarter[4] for quarter in quarters} == {1}
    assert math.isclose(sum(side_m(q) for q in quarters) / 4, side_m(whole) / 2, rel_tol=0.01)
    assert splittable(whole, min_side_m=200, max_depth=8)
    assert not splittable((*whole[:4], 8), min_side_m=200, max_depth=8)
    small = (-1.55, 53.80, -1.546, 53.803, 3)  # about 270 m wide
    assert not splittable(small, min_side_m=200, max_depth=8)


@anyio
async def test_a_dense_centre_is_split_and_every_place_comes_back_once():
    google = FakeGoogle(TOWN)
    pages, records = await _all(google)

    assert sorted(record.source_record_id for record in records) == sorted(p["id"] for p in TOWN)
    assert pages[-1].resume_token is None and all(page.resume_token for page in pages[:-1])

    # The probe never asks for a paid field, and is what decides the splitting.
    assert google.probes and all(request["mask"] == PROBE_MASK for request in google.probes)
    leaves = {_rect(request) for request in google.harvests}
    widths = sorted(east - west for west, _, east, _ in leaves)
    assert widths[0] <= (LEEDS.east - LEEDS.west) / 8 + 1e-9  # three levels down, at least

    # Paid requests are the sum over leaf tiles of ceil(n / 20): nothing above a leaf is paid for.
    def inside(leaf):
        west, south, east, north = leaf
        return sum(1 for p in TOWN if south <= p["location"]["latitude"] <= north and west <= p["location"]["longitude"] <= east)

    assert all(0 < inside(leaf) < 60 for leaf in leaves)
    assert len(google.harvests) == sum(math.ceil(inside(leaf) / 20) for leaf in leaves)


@anyio
async def test_requests_carry_the_key_in_a_header_and_restrict_by_rectangle_and_type():
    google = FakeGoogle(grid(5, LEEDS))
    await _all(google)
    for request in google.requests:
        assert request["key"] == KEY
        body = request["body"]
        assert body["textQuery"] == "dental clinic"
        assert body["includedType"] == "dentist" and body["strictTypeFiltering"] is True
        assert "locationBias" not in body and "rectangle" in body["locationRestriction"]
        assert body["pageSize"] == 20
    assert passes(["dental_clinic", "dental_clinic", "not_a_google_type"])[1].included_type is None


@anyio
async def test_an_empty_region_costs_one_probe_and_no_paid_request():
    google = FakeGoogle([])
    pages, records = await _all(google)
    assert (pages, records) == ([], []) and len(google.probes) == 1 and google.harvests == []


@anyio
async def test_a_tile_that_cannot_be_split_further_is_accepted_and_reported():
    tiny = BBox(west=-1.5500, south=53.8000, east=-1.5490, north=53.8006)
    google = FakeGoogle(grid(100, tiny))
    said: list[str] = []
    _, records = await _all(google, context(google, messages=said), box=tiny)
    assert len(records) == 60 and any("some may be missing" in message for message in said)


@anyio
async def test_a_harvest_that_finds_more_than_the_probe_is_split_once():
    google = FakeGoogle(grid(90, LEEDS), probe_limit=30)
    _, records = await _all(google)
    assert len({record.source_record_id for record in records}) == len(records) == 90
    assert len({_rect(request) for request in google.harvests}) == 5  # the leaf, then its four quarters


@anyio
async def test_a_circle_is_cut_from_its_bounding_box():
    google = FakeGoogle(grid(49, LEEDS))
    centre = (53.80, -1.54)
    _, records = await _all(google, center=centre, radius_km=1.5)
    assert 0 < len(records) < 49
    from prospektor.discovery.geocode import haversine_km

    assert all(haversine_km(*centre, record.lat, record.lng) <= 1.5 for record in records)


# Budget


@anyio
async def test_the_budget_cuts_off_cleanly_and_keeps_what_was_returned():
    google = FakeGoogle(TOWN)
    ctx = context(google, max_calls=40)
    kept = []
    with pytest.raises(SourceBudgetExceeded):
        async for page in connector().search(query(), ctx):
            kept.append(page)
    assert len(google.requests) == 40 == ctx.budget.calls
    assert ctx.budget.usd == USD_PER_HARVEST_CALL * len(google.harvests)


@anyio
async def test_a_spend_cap_counts_paid_requests_only():
    google = FakeGoogle(grid(100, LEEDS))
    ctx = context(google, max_calls=None, max_usd=Decimal("0.07"))
    with pytest.raises(SourceBudgetExceeded):
        async for _ in connector().search(query(), ctx):
            pass
    assert len(google.harvests) == 2 and len(google.probes) > 2


@anyio
async def test_it_does_not_run_without_a_cap_or_without_the_orgs_key():
    google = FakeGoogle(grid(5, LEEDS))
    with pytest.raises(SourceBudgetExceeded):
        await _all(google, context(google, max_calls=None))
    with pytest.raises(SourceRejected):
        await _all(google, context(google, credential=None))
    assert google.requests == []


@anyio
async def test_a_search_past_its_deadline_stops():
    google = FakeGoogle(grid(5, LEEDS))
    ctx = context(google)
    ctx.deadline = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(SourceError) as stopped:
        await _all(google, ctx)
    assert stopped.value.retry is False and google.requests == []


# Resumption


@anyio
async def test_a_restart_continues_from_the_stored_token_and_pays_for_no_stored_page_again():
    google = FakeGoogle(TOWN)
    stored, token = [], None
    async for page in connector().search(query(), context(google)):
        stored.append(page)
        token = page.resume_token
        if len(stored) == 7:
            break
    paid_before = [(_rect(r), r["body"].get("pageToken")) for r in google.harvests]
    assert token and "seen" in decode_token(token)
    assert KEY not in token and KEY not in str(decode_token(token))

    again = FakeGoogle(TOWN)
    rest = [page async for page in connector().search(query(), context(again), token)]
    paid_after = [(_rect(r), r["body"].get("pageToken")) for r in again.harvests]

    assert not set(paid_before) & set(paid_after)
    ids = [record.source_record_id for page in (*stored, *rest) for record in page.records]
    assert sorted(ids) == sorted(p["id"] for p in TOWN)
    assert rest[-1].resume_token is None


@anyio
async def test_a_long_probe_checkpoints_with_an_empty_page():
    google = FakeGoogle(TOWN)
    first = await anext(connector().search(query(), context(google)))
    assert first.records == [] and first.resume_token and google.harvests == []
    rest = [page async for page in connector().search(query(), context(google), first.resume_token)]
    assert len({r.source_record_id for page in rest for r in page.records}) == len(TOWN)


@anyio
async def test_a_refused_page_token_after_a_restart_starts_that_leaf_again():
    google = FakeGoogle(grid(50, LEEDS))
    first = await anext(connector().search(query(), context(google)))
    google.stale_cursors = True
    rest = [page async for page in connector().search(query(), context(google), first.resume_token)]
    ids = [record.source_record_id for page in (first, *rest) for record in page.records]
    assert sorted(ids) == sorted(p["id"] for p in google.places)  # nothing twice, nothing lost


def test_a_token_from_another_version_is_refused():
    from prospektor.sources.resume import encode_token

    with pytest.raises(SourceError):
        google_places._State.load(encode_token({"v": 0}))


# Errors


def _error(status: int, api_status: str, message: str, **more) -> httpx.Response:
    return httpx.Response(status, json={"error": {"status": api_status, "message": message, **more}}, headers=more.pop("headers", {}))


@anyio
@pytest.mark.parametrize(
    ("response", "raised", "retry"),
    [
        (_error(400, "INVALID_ARGUMENT", "API key not valid. Please pass a valid API key."), SourceRejected, None),
        (_error(403, "PERMISSION_DENIED", "Places API (New) has not been used in project 1 before or it is disabled."), SourceRejected, None),
        (_error(401, "UNAUTHENTICATED", "no"), SourceRejected, None),
        (_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded"), SourceError, True),
        (_error(503, "UNAVAILABLE", "try later"), SourceError, True),
        (_error(400, "INVALID_ARGUMENT", "Invalid rectangle"), SourceError, False),
        (httpx.Response(200, content=b"<html>"), SourceError, False),
    ],
)
async def test_googles_answers_map_to_the_frameworks_errors(response, raised, retry):
    google = FakeGoogle(grid(5, LEEDS), fail_next=[response])
    with pytest.raises(raised) as caught:
        await _all(google)
    if retry is not None:
        assert caught.value.retry is retry
    assert KEY not in str(caught.value) and "googleapis" not in str(caught.value)
    assert len(google.requests) == 1  # a refused key is not tried again


@anyio
async def test_a_429_passes_on_retry_after_and_a_timeout_is_retryable():
    busy = httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}}, headers={"Retry-After": "7"})
    google = FakeGoogle(grid(5, LEEDS), fail_next=[busy])
    with pytest.raises(SourceError) as caught:
        await _all(google)
    assert caught.value.retry_after_s == 7.0

    def slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    ctx = context(google)
    ctx.http = httpx.AsyncClient(transport=httpx.MockTransport(slow))
    with pytest.raises(SourceError) as caught:
        await _all(google, ctx)
    assert caught.value.retry is True and "googleapis" not in str(caught.value)


@anyio
async def test_an_error_message_never_repeats_the_key():
    echo = _error(400, "INVALID_ARGUMENT", f"API key {KEY} not valid")
    google = FakeGoogle([], fail_next=[echo])
    with pytest.raises(SourceRejected) as caught:
        await _all(google)
    assert KEY not in str(caught.value)


@anyio
async def test_check_accepts_a_working_key_and_rejects_another():
    google = FakeGoogle(grid(3, LEEDS))
    await connector().check(KEY, google.client())
    assert google.requests[-1]["mask"] == PROBE_MASK and google.requests[-1]["body"]["pageSize"] == 1
    with pytest.raises(SourceRejected):
        await connector().check("another-key", google.client())


# Records


@anyio
async def test_a_place_becomes_an_org_scoped_record_with_every_value_tagged():
    google = FakeGoogle([place("ChIJ1", 53.80, -1.55, name="Smile Dental")])
    _, [record] = await _all(google)

    assert (record.source, record.source_record_id, record.data_scope) == ("google_places", "ChIJ1", "org")
    assert record.name == "Smile Dental" and record.geo_precision == "point" and record.release is None
    assert (record.address.country, record.address.locality, record.address.postcode) == ("GB", "Leeds", "LS1 4AP")
    assert [phone.value for phone in record.phones] == ["+441134960000"]
    assert [site.value for site in record.websites] == ["https://ChIJ1.example"]
    assert {value.source for value in (*record.phones, *record.websites)} == {"google_places"}
    assert record.emails == []  # Google has no email field
    assert "dental_clinic" in record.category_ids and record.source_categories[0] == "dentist"
    assert record.operating_status == "open"


@anyio
async def test_closed_nameless_and_countryless_places_are_left_out():
    bare = place("c", 53.80, -1.55)
    bare["addressComponents"] = []
    google = FakeGoogle(
        [
            place("a", 53.80, -1.55, businessStatus="CLOSED_PERMANENTLY"),
            place("b", 53.80, -1.55, displayName={}),
            bare,
            place("d", 53.80, -1.55, businessStatus="CLOSED_TEMPORARILY"),
        ]
    )
    ctx = context(google)
    asked = query().model_copy(update={"countries": ["GB", "IE"]})
    records = [r async for page in connector().search(asked, ctx) for r in page.records]
    assert [(r.source_record_id, r.operating_status) for r in records] == [("d", "temporarily_closed")]

    # With one country searched, a place that names none is taken to be in it.
    one = [r async for page in connector().search(query(), context(google)) for r in page.records]
    assert sorted(r.source_record_id for r in one) == ["c", "d"]


@anyio
async def test_the_places_lake_refuses_a_google_record(tmp_path):
    google = FakeGoogle([place("ChIJ1", 53.80, -1.55)])
    _, records = await _all(google)
    with pytest.raises(OrgScopedData):
        writer.stage(records, tmp_path / "staging")
    assert not list((tmp_path / "staging").glob("*.ndjson*"))


def test_the_estimate_is_a_range_from_the_open_sources_count():
    estimate = connector().estimate(query(expected_places=200))
    assert (estimate.requests_min, estimate.requests_max) == (20, 60)
    assert (estimate.usd_min, estimate.usd_max) == (Decimal("0.350"), Decimal("1.050"))
    assert connector().estimate(query()).requests_min == 2


CLEANING = [
    "air_duct_cleaning_service", "b2b_cleaning_and_waste_management", "carpet_cleaning", "cleaning_products_supplier",
    "cleaning_service", "dry_cleaning", "home_cleaning", "industrial_cleaning_service", "office_cleaning",
    "pool_cleaning", "solar_panel_cleaning",
]  # fmt: skip


def test_a_broad_word_runs_a_few_general_passes():
    asked = [pass_.category_id for pass_ in passes(CLEANING)]
    assert len(asked) == google_places.MAX_PASSES and "cleaning_service" in asked
    # Office and industrial cleaning sit under cleaning service: its pass finds them.
    every = [pass_.category_id for pass_ in passes(CLEANING, limit=20)]
    assert len(every) == 9 and "office_cleaning" not in every
    assert [pass_.category_id for pass_ in passes(CLEANING, limit=1)] == ["cleaning_service"]


def test_a_child_with_its_own_google_type_keeps_its_pass():
    asked = {pass_.category_id: pass_.included_type for pass_ in passes(["ceiling_and_roofing_repair_and_service", "roofing"])}
    assert asked == {"ceiling_and_roofing_repair_and_service": None, "roofing": "roofing_contractor"}


def test_the_estimate_counts_the_passes_that_run_and_says_when_some_were_cut():
    one = connector().estimate(query(expected_places=200))
    many = connector().estimate(query(expected_places=200).model_copy(update={"category_ids": CLEANING}))
    assert many.requests_min == one.requests_min * google_places.MAX_PASSES
    assert one.note is None and many.note.startswith("Google Places asks about 3 of 9 categories")
