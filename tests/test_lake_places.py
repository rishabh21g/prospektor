"""The `Places` port over the lake: the same answers as local mode's `OvertureExtract` for one Overture source."""

import pytest
from lake_fixtures import (
    RELEASE,
    SYDNEY,
    FakeBulkConnector,
    fixture_lake,
    overture_row,
    record,
    write_overture_release,
    write_v1_extract,
)

from prospektor.core.dedupe import dedupe
from prospektor.core.ids import place_key
from prospektor.lake.ingest import ingest_release
from prospektor.lake.layout import Lake
from prospektor.lake.places import MANY_SOURCES, LakePlaces, decode_pins, encode_pins
from prospektor.lake.query import LakeReader
from prospektor.pipeline.local_ports import OvertureExtract
from prospektor.pipeline.ports import Places
from prospektor.sources.base import Country
from prospektor.sources.bulk.overture import OvertureConnector
from prospektor.sources.errors import SourceUnavailable

DENTAL = ["dental_clinic"]

# Businesses apart from one another, so dedupe and entity resolution have nothing to merge.
ROWS = [
    overture_row(
        "ov-01", " Coastline Dental Care ", lat=-33.8915, lng=151.2767, phones=["(02) 5550 1234", "junk"],
        websites=["facebook.com/coastlinedental", "https://coastlinedentalcare.com.au/contact"],
        emails=["Reception@CoastlineDentalCare.com.au", "you@example.com"], socials=["https://www.facebook.com/coastlinedental"],
        confidence=0.93,
    ),
    overture_row("ov-02", "Harbour Orthodontics", lat=-33.86, lng=151.20, websites=["facebook.com/harbourortho"],
                 hierarchy=["health_care", "outpatient_care_facility", "dental_clinic", "orthodontics"],
                 category="orthodontics", confidence=0.71),
    overture_row("ov-03", "Westside Smiles", lat=-33.815, lng=151.00, locality="Parramatta", postcode="2150",
                 phones=["+61 2 9000 0003"], emails=["jane.smith@westsidesmiles.com.au"], confidence=0.88),
    overture_row("ov-04", "Low Confidence Dental", lat=-33.90, lng=151.10, confidence=0.3),
    overture_row("ov-05", "Closed Dental", lat=-33.91, lng=151.11, operating_status="permanently_closed"),
    overture_row("ov-06", "Paused Dental", lat=-33.92, lng=151.12, operating_status="temporarily_closed"),
    overture_row("ov-07", "Corner Cafe", lat=-33.93, lng=151.13, hierarchy=["food_and_drink", "cafe"],
                 basic_category="cafe", category="cafe"),
    overture_row("ov-08", "No Hierarchy Dental", lat=-33.94, lng=151.14, hierarchy=None, category=None, locality="Bondi"),
    overture_row("ov-09", "Bondi Two", lat=-33.95, lng=151.15, locality="Bondi", postcode="2026"),
    overture_row("ov-10", "Bondi Three", lat=-33.96, lng=151.16, locality="bondi", postcode="2027"),
    overture_row("ov-11", "Outside The Box", lat=-35.0, lng=151.2),
]  # fmt: skip
# A second record of ov-01's business, 20 m away, with a phone of its own: dedupe merges the two.
DUPLICATE = overture_row(
    "ov-12", "Coastline Dental", lat=-33.8916, lng=151.2768, phones=["02 5550 9999"],
    websites=["coastlinedentalcare.com.au"], emails=["hello@coastlinedentalcare.com.au"], confidence=0.8,
)  # fmt: skip


def both(tmp_path, rows) -> tuple[OvertureExtract, LakePlaces]:
    """The local extract and the lake adapter over the same rows, both in local mode under one home."""
    home = tmp_path / "home"
    write_v1_extract(home, SYDNEY, [row for row in rows if row["lat"] > -34.0])
    connector = OvertureConnector(location=write_overture_release(tmp_path / "upstream", rows))
    return OvertureExtract(home), LakePlaces.local(home, connector)


@pytest.fixture(autouse=True)
def pinned_release(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", RELEASE)


def by_id(leads):
    return sorted(leads, key=lambda lead: lead.id)


def shown(leads):
    """The leads as a client sees them: the lake also carries each one's member records, which the local extract has not."""
    return [lead.model_dump() for lead in leads]


def test_the_adapter_is_a_places_port():
    places: Places = LakePlaces(LakeReader(Lake(".")), lambda: {"overture": RELEASE})
    assert (places.source, places.release()) == ("overture", RELEASE)


@pytest.mark.parametrize("categories", [DENTAL, ["orthodontics"], ["cafe", "dental_clinic"], ["food_and_drink"], ["plumbing"]])
@pytest.mark.parametrize("min_confidence", [0.0, 0.6, 0.9])
def test_a_single_overture_source_gives_the_candidates_overture_extract_gives(tmp_path, categories, min_confidence):
    v1, lake = both(tmp_path, ROWS)
    release = v1.release()
    assert lake.release() == release and lake.source == v1.source == "overture"

    expected = by_id(v1.candidates(SYDNEY, release, categories, min_confidence))
    found = by_id(lake.candidates(SYDNEY, release, categories, min_confidence))

    assert shown(found) == shown(expected)
    if categories == DENTAL and min_confidence == 0.0:
        assert [lead.id for lead in found] == ["ov-01", "ov-02", "ov-03", "ov-04", "ov-06", "ov-08", "ov-09", "ov-10"]


def test_a_broad_category_also_finds_a_place_that_names_only_its_narrow_one(tmp_path):
    """The one intended difference: the local extract matches `basic_category` by name only, never through the tree."""
    v1, lake = both(tmp_path, ROWS)
    release = v1.release()
    expected = {lead.id for lead in v1.candidates(SYDNEY, release, ["health_care"], 0.0)}
    found = {lead.id for lead in lake.candidates(SYDNEY, release, ["health_care"], 0.0)}
    assert found - expected == {"ov-08"} and expected <= found


def test_the_region_is_extracted_on_the_first_search_and_local_afterwards(tmp_path):
    v1, lake = both(tmp_path, ROWS)
    release = lake.release()
    assert v1.is_local(SYDNEY, release) and not lake.is_local(SYDNEY, release)
    lake.candidates(SYDNEY, release, DENTAL, 0.6)
    assert lake.is_local(SYDNEY, release)


def test_place_postcodes_match_v1(tmp_path):
    v1, lake = both(tmp_path, ROWS)
    release = v1.release()
    assert lake.place_postcodes(SYDNEY, release) == v1.place_postcodes(SYDNEY, release) == {
        "sydney": {"2000"}, "bondi": {"2000", "2026", "2027"},
    }  # fmt: skip


def test_the_vocabulary_is_the_whole_taxonomy_and_holds_every_name_v1_found_in_the_region(tmp_path):
    v1, lake = both(tmp_path, ROWS)
    release = v1.release()
    assert v1.vocabulary(SYDNEY, release) <= lake.vocabulary(SYDNEY, release)
    assert "plumbing" in lake.vocabulary(SYDNEY, release)  # a category absent from the region is still a category


def test_duplicates_come_back_resolved_as_v1s_dedupe_would_leave_them(tmp_path):
    v1, lake = both(tmp_path, [*ROWS, DUPLICATE])
    release = v1.release()

    expected = by_id(dedupe(v1.candidates(SYDNEY, release, DENTAL, 0.6)))
    found = by_id(lake.candidates(SYDNEY, release, DENTAL, 0.6))

    assert shown(found) == shown(expected)
    merged = found[0]
    assert [(record.source, record.record_id) for record in merged.records] == [("overture", "ov-01"), ("overture", "ov-12")]
    assert merged.id == "ov-01" and [phone.value for phone in merged.phones] == ["+61255501234", "+61255509999"]
    assert by_id(dedupe(found)) == found  # resolving again changes nothing
    (resolved,) = [lead for lead in lake.resolved(SYDNEY, release, DENTAL, 0.6) if lead.anchor[1] == "ov-01"]
    assert resolved.place_key == place_key("overture", "ov-01")
    assert [(m.source_record_id, m.match_rule, m.match_score) for m in resolved.members] == [
        ("ov-01", "R3", 0.95), ("ov-12", "R3", 0.95),
    ]  # fmt: skip


def test_a_lead_keeps_the_place_key_milestone_1_stored_for_it(tmp_path):
    """The Postgres lead store keys a lead by `place_key(lead.source, lead.id)`; that must not move."""
    v1, lake = both(tmp_path, [*ROWS, DUPLICATE])
    release = v1.release()
    before = {place_key(lead.source, lead.id) for lead in dedupe(v1.candidates(SYDNEY, release, DENTAL, 0.6))}
    after = {place_key(lead.source, lead.id) for lead in lake.candidates(SYDNEY, release, DENTAL, 0.6)}
    assert after == before


def test_two_sources_resolve_into_one_lead_per_business(tmp_path):
    lake, _ = fixture_lake(tmp_path / "lake", per_country=6)
    extra = Lake(tmp_path / "lake")
    same_business = [
        record("alltheplaces", "atp-1", "AU Dental 0000", phones=("+61290000000",), lat=-33.8701, confidence=None,
               emails=("frontdesk@au-dental.com",), brand_wikidata="Q7"),
    ]  # fmt: skip
    ingest_release(
        FakeBulkConnector("alltheplaces", same_business), FakeBulkConnector("alltheplaces", []).release(RELEASE),
        [Country(code="AU")], extra, taxonomy_version="test",
    )  # fmt: skip
    pins = {"overture": RELEASE, "foursquare_os": RELEASE, "alltheplaces": RELEASE}
    places = LakePlaces(LakeReader(lake), lambda: pins)
    release = places.release()
    assert places.source == MANY_SOURCES and places.pins(release) == pins and places.is_local(SYDNEY, release)

    leads = places.candidates(SYDNEY, release, DENTAL, 0.6)
    resolved = places.resolved(SYDNEY, release, DENTAL, 0.6)

    # Six Overture dentists and six Foursquare ones on the same pins and phones are six businesses.
    assert len(leads) == 6 and all(lead.source == "overture" for lead in leads)
    first = next(lead for lead in resolved if lead.anchor == ("overture", "overture-AU-0000"))
    assert [(m.source, m.match_rule) for m in first.members] == [
        ("alltheplaces", "R4"), ("foursquare_os", "R4"), ("overture", "R4"),
    ]  # fmt: skip
    assert first.primary.name == "AU Dental 0000" and first.chain_key == "Q7"
    assert first.confidence == pytest.approx(1.0)
    lead = next(lead for lead in leads if lead.id == "overture-AU-0000")
    assert [(email.value, email.source) for email in lead.emails] == [("frontdesk@au-dental.com", "alltheplaces")]


def test_a_search_pinned_to_a_release_the_lake_lost_fails_as_unavailable(tmp_path):
    lake, _ = fixture_lake(tmp_path, per_country=2)
    places = LakePlaces(LakeReader(lake), lambda: {"overture": "2026-01-01.0"})
    with pytest.raises(SourceUnavailable):
        places.candidates(SYDNEY, places.release(), DENTAL, 0.6)


def test_pins_survive_the_one_string_the_port_carries():
    one, many = {"overture": RELEASE}, {"overture": RELEASE, "foursquare_os": "2026-09-15"}
    assert encode_pins(one) == RELEASE and decode_pins(RELEASE, ["overture"]) == one
    assert encode_pins(many) == f"foursquare_os=2026-09-15;overture={RELEASE}"
    assert decode_pins(encode_pins(many), sorted(many)) == many
    with pytest.raises(ValueError):
        decode_pins(RELEASE, sorted(many))
