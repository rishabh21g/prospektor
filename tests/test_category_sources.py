"""Every source is filtered with the canonical set a search resolved: a broad category includes the narrow
ones, Overture's alternates count, and a source category below a mapped one belongs to it."""

import duckdb
import pytest
from lake_fixtures import RELEASE, SYDNEY, overture_row, write_overture_release, write_v1_extract

from prospektor.discovery.overture import query_places
from prospektor.lake.layout import Lake
from prospektor.lake.places import LakePlaces
from prospektor.pipeline.local_ports import OvertureExtract
from prospektor.sources.bulk.overture import OvertureConnector
from prospektor.taxonomy.mapping import load_mapping


@pytest.fixture(autouse=True)
def pinned_release(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", RELEASE)


# Children: a broad category includes the narrow ones in local mode as on the server.

ROWS = [
    overture_row("ov-1", "Tree Dental", lat=-33.88, lng=151.20),
    # Overture leaves `hierarchy` empty for some places; only `basic_category` says what they are.
    overture_row("ov-2", "Basic Dental", lat=-33.89, lng=151.21, hierarchy=None, category=None),
    overture_row("ov-3", "Corner Cafe", lat=-33.90, lng=151.22, hierarchy=["food_and_drink", "cafe"],
                 basic_category="cafe", category="cafe"),
]  # fmt: skip


def test_a_broad_category_finds_a_place_known_only_by_its_basic_category_in_local_mode_too(tmp_path):
    home = tmp_path / "home"
    write_v1_extract(home, SYDNEY, ROWS)
    connector = OvertureConnector(location=write_overture_release(tmp_path / "upstream", ROWS))
    local = OvertureExtract(home).candidates(SYDNEY, RELEASE, ["health_care"], 0.0)
    server = LakePlaces.local(tmp_path / "server", connector).candidates(SYDNEY, RELEASE, ["health_care"], 0.0)
    assert sorted(lead.id for lead in local) == sorted(lead.id for lead in server) == ["ov-1", "ov-2"]


# Overture's alternate categories

ALTERNATE = overture_row(
    "ov-9", "Bakery Cafe", lat=-33.91, lng=151.23, hierarchy=["food_and_drink", "cafe"], basic_category="cafe",
    category="cafe", alternates=["bakery"],
)


def test_a_place_is_found_by_its_alternate_category_on_the_server_and_locally(tmp_path):
    rows = [*ROWS, ALTERNATE]
    home = tmp_path / "home"
    write_v1_extract(home, SYDNEY, rows)
    connector = OvertureConnector(location=write_overture_release(tmp_path / "upstream", rows))
    server = LakePlaces.with_overture(Lake(tmp_path / "lake"), tmp_path / "lake", connector=connector)
    local = OvertureExtract(home)
    for places in (server, local):
        found = places.candidates(SYDNEY, RELEASE, ["bakery"], 0.0)
        assert [(lead.id, lead.category) for lead in found] == [("ov-9", "cafe")]  # the primary stays the category


def test_an_extract_made_before_alternates_were_kept_is_still_read(tmp_path):
    path = tmp_path / "old.parquet"
    current = write_v1_extract(tmp_path / "home", SYDNEY, [ALTERNATE])
    duckdb.execute(f"COPY (SELECT * EXCLUDE (alternates) FROM read_parquet('{current}')) TO '{path}' (FORMAT parquet)")
    assert [row["id"] for row in query_places(path, ["cafe"], 0.0)] == ["ov-9"]
    assert query_places(path, ["bakery"], 0.0) == []


# Foursquare's labels are paths; a deeper label belongs to its mapped ancestor.


def test_a_foursquare_label_below_a_mapped_one_maps_to_its_ancestor():
    mapping = load_mapping("foursquare_os")
    assert mapping.canonical(["Dining and Drinking > Restaurant > Italian Restaurant"]) == ["restaurant"]
    assert mapping.canonical(["Health and Medicine > Dentist > Pediatric Dentist"]) == ["dental_clinic"]
    # A broader mapping still qualifies nothing, at any depth.
    assert mapping.canonical(["Health and Medicine > Medical Center > Walk-in Clinic"]) == []
    assert mapping.canonical(["Landmarks and Outdoors > Park"]) == []


def test_an_alltheplaces_tag_with_several_values_maps_each():
    assert load_mapping("alltheplaces").canonical(["amenity=cafe;restaurant"]) == ["restaurant", "cafe"]


@pytest.mark.parametrize(
    ("source", "category", "canonical"),
    [
        ("foursquare_os", "Business and Professional Services > Home Improvement Service > Roofer", "roofing"),
        ("foursquare_os", "Business and Professional Services > Home Improvement Service > Heating, Ventilating and Air Conditioning Contractor", "hvac_service"),
        ("foursquare_os", "Business and Professional Services > Home Improvement Service > Painter", "painting"),
        ("alltheplaces", "craft=roofer", "roofing"),
        ("alltheplaces", "craft=hvac", "hvac_service"),
    ],
)
def test_the_open_sources_know_the_common_trades(source, category, canonical):
    assert load_mapping(source).canonical([category]) == [canonical]
