"""The places a worker reads: Overture extracted per region into the lake, resolved with whatever other
source has been ingested there whole (`prospektor/workers/runtime.py::lake_places`)."""

import pytest
from lake_fixtures import RELEASE, SYDNEY, FakeBulkConnector, overture_row, record, write_overture_release

from prospektor.discovery.categories import resolve_categories
from prospektor.lake.ingest import ingest_release
from prospektor.lake.layout import Lake
from prospektor.lake.places import MANY_SOURCES, LakePlaces
from prospektor.pipeline.models import Plan
from prospektor.sources.base import Country
from prospektor.sources.bulk.overture import OvertureConnector

ABSENT = "civil_rights_lawyer,patent_law"  # canonical ids with no place in the fixture region
ROWS = [
    overture_row("ov-01", "Coastline Dental Care", lat=-33.8915, lng=151.2767, phones=["(02) 5550 1234"], websites=["https://coastlinedentalcare.com.au"], confidence=0.93),
    overture_row("ov-02", "Westside Smiles", lat=-33.815, lng=151.00, phones=["+61 2 9000 0003"], confidence=0.88),
]  # fmt: skip
OTHERS = ["alltheplaces", "foursquare_os"]


@pytest.fixture(autouse=True)
def pinned_release(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", RELEASE)


def worker_places(tmp_path) -> tuple[LakePlaces, Lake]:
    lake = Lake(tmp_path / "lake")
    connector = OvertureConnector(location=write_overture_release(tmp_path / "upstream", ROWS))
    return LakePlaces.with_overture(lake, tmp_path / "lake", also=OTHERS, connector=connector), lake


def test_a_canonical_category_with_no_place_in_the_region_is_an_empty_result(tmp_path):
    places, _ = worker_places(tmp_path)
    release = places.release()

    categories = resolve_categories(ABSENT, places.vocabulary(SYDNEY, release))

    assert categories == ["civil_rights_lawyer", "patent_law"]
    assert places.candidates(SYDNEY, release, categories, 0.0) == []


def test_overture_alone_is_extracted_on_first_use_and_keeps_its_own_name(tmp_path):
    places, _ = worker_places(tmp_path)
    release = places.release()

    assert (places.source, release, places.is_local(SYDNEY, release)) == ("overture", RELEASE, False)
    found = places.candidates(SYDNEY, release, resolve_categories("dentist", places.vocabulary(SYDNEY, release)), 0.0)
    assert sorted(lead.name for lead in found) == ["Coastline Dental Care", "Westside Smiles"]
    assert places.is_local(SYDNEY, release)


def test_a_source_ingested_whole_joins_the_search_and_resolves_into_the_same_business(tmp_path):
    places, lake = worker_places(tmp_path)
    before = places.release()
    same_business = [
        record("alltheplaces", "atp-1", "Coastline Dental Care", lat=-33.8915, lng=151.2767, phones=("+61255501234",),
               emails=("frontdesk@coastlinedentalcare.com.au",), confidence=None),
    ]  # fmt: skip
    connector = FakeBulkConnector("alltheplaces", same_business)
    ingest_release(connector, connector.release(RELEASE), [Country(code="AU")], lake, taxonomy_version="test")

    after = places.release()
    leads = places.candidates(SYDNEY, after, ["dental_clinic"], 0.0)

    assert places.pins(after) == {"overture": RELEASE, "alltheplaces": RELEASE}
    # Two records of one business are one lead, which gains the email only the second source had.
    assert sorted(lead.name for lead in leads) == ["Coastline Dental Care", "Westside Smiles"]
    bondi = next(lead for lead in leads if lead.name == "Coastline Dental Care")
    assert (bondi.source, [email.value for email in bondi.emails]) == ("overture", ["frontdesk@coastlinedentalcare.com.au"])
    # A search planned before the second source arrived still reads exactly what it pinned.
    assert places.pins(before) == {"overture": RELEASE}
    assert [lead.emails for lead in places.candidates(SYDNEY, before, ["dental_clinic"], 0.0) if lead.name == "Coastline Dental Care"] == [[]]


def test_a_plan_made_under_one_name_is_read_under_another():
    plan = Plan.model_construct(releases={"overture": RELEASE})

    assert plan.release_for("overture") == RELEASE and plan.release_for(MANY_SOURCES) == RELEASE


def test_the_region_is_fetched_while_the_plan_says_so_not_later_in_silence(tmp_path):
    places, _ = worker_places(tmp_path)
    release = places.release()
    assert not places.is_local(SYDNEY, release)

    places.vocabulary(SYDNEY, release)

    # The plan stage asks for the vocabulary right after announcing the download.
    assert places.is_local(SYDNEY, release)
