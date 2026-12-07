"""What a user types for a business category resolves to one canonical set: the same on the server as
in local mode, in the API's estimate, its submit check and its suggestions."""

import asyncio

import pytest
from lake_fixtures import RELEASE

from prospektor.discovery import categories as local_categories
from prospektor.discovery.categories import UnknownCategory
from prospektor.interfaces.api_v2.errors import ApiError
from prospektor.interfaces.api_v2.estimates import category_ids
from prospektor.interfaces.api_v2.routers.categories import Index
from prospektor.interfaces.api_v2.routers.searches import check_categories, stage_search
from prospektor.interfaces.api_v2.schemas.searches import SearchParams
from prospektor.pipeline.models import Search
from prospektor.pipeline.stages.plan import plan
from prospektor.taxonomy.resolve import resolve_categories
from prospektor.taxonomy.tree import load


@pytest.fixture(autouse=True)
def pinned_release(monkeypatch):
    monkeypatch.setenv("PROSPEKTOR_OVERTURE_RELEASE", RELEASE)


# What people type: plurals, case, accents, trade words, several at once.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Dentists", ["dental_clinic"]),
        ("dentistry", ["dental_clinic"]),
        ("dental clinics", ["dental_clinic"]),
        ("dentist clinic", ["dental_clinic"]),
        ("orthodontists", ["orthodontics"]),
        ("plumbers", ["plumbing"]),
        ("PLUMBER", ["plumbing"]),
        ("cafe, coffee shop", ["cafe", "coffee_shop"]),
        ("Cafés", ["cafe"]),
        ("vets", ["veterinary_care"]),
        ("veterinary clinic", ["veterinary_care"]),
        ("lawyers", ["attorney_or_law_firm"]),
        ("hairdressers", ["hair_salon"]),
        ("physiotherapists", ["physical_therapy"]),
        ("roofers", ["ceiling_and_roofing_repair_and_service", "roofing"]),
        ("roofing contractors", ["roofing"]),
        ("bakeries", ["bakery"]),
        ("pharmacies", ["pharmacy"]),
        ("mechanic", ["automotive_repair"]),
        ("car repair", ["automotive_repair"]),
        ("restaurants & bars", ["restaurant", "bar"]),
        ("plumbers and electricians", ["plumbing", "electrician"]),
        ("arts and entertainment", ["arts_and_entertainment"]),  # a label with "and" in it stays one
        ("bed & breakfast", ["bed_and_breakfast"]),
        ("churches", ["christian_place_of_worship"]),
        ("health", ["health_care"]),
        ("accounting firm", ["accountant"]),
        ("daycare", ["child_care_and_day_care"]),
    ],
)
def test_what_people_type_resolves_to_the_category_they_mean(text, expected):
    assert resolve_categories(text) == expected


@pytest.mark.parametrize("singular", ["doctor", "dentist", "lawyer", "vet", "cleaner", "realtor", "roofer"])
def test_a_plural_resolves_as_its_singular(singular):
    assert resolve_categories(f"{singular}s") == resolve_categories(singular)


def test_an_unknown_word_is_still_refused():
    for text in ("zeppelin hangar", "zzqx"):
        with pytest.raises(UnknownCategory):
            resolve_categories(text)


REGION_VOCABULARY = {"health_care", "outpatient_care_facility", "dental_clinic", "general_dentistry", "cafe"}


@pytest.mark.parametrize("text", ["Dentists", "dentistry", "dentist, cafe", "plumbers", "health", "dental_clinic"])
def test_local_mode_resolves_as_the_server_does(text):
    """Local mode used to resolve against the region's names, the server against the whole taxonomy."""
    assert local_categories.resolve_categories(text, REGION_VOCABULARY) == resolve_categories(text)


def test_a_name_only_the_local_extract_knows_still_resolves_locally():
    assert local_categories.resolve_categories("brand_new_overture_name", {"brand_new_overture_name"}) == [
        "brand_new_overture_name"
    ]


class _RegionPlaces:
    """A Places port whose vocabulary is one region's names, as local mode's extract gives."""

    source = "overture"

    def release(self):
        return RELEASE

    def is_local(self, bbox, release):
        return True

    def vocabulary(self, bbox, release):
        return REGION_VOCABULARY


class _Silent:
    async def emit(self, search_id, event):
        return None


def test_the_plan_stage_resolves_with_the_shared_resolver():
    from types import SimpleNamespace

    ports = SimpleNamespace(places=_RegionPlaces(), events=_Silent(), geocodes=None)
    search = Search(id="srch_1", category="Dentists, health", region="-33.87,151.21", radius_km=5)
    the_plan = asyncio.run(plan(search, ports))
    assert the_plan.categories == resolve_categories("Dentists, health") == ["dental_clinic", "health_care"]


@pytest.mark.parametrize("text", ["dentists", "plumbers", "vets", "Cafés", "mechanic", "dentistry"])
def test_the_first_suggestion_is_what_a_search_for_the_same_words_runs(text):
    found = Index(load()).search(text, 10)
    assert [category_id for category_id, _ in found[: len(resolve_categories(text))]] == resolve_categories(text)


def test_estimate_and_submit_read_the_same_categories_when_both_fields_are_sent():
    params = SearchParams(region="Austin", category="dentist", categories=["cafe"])
    asked = stage_search(params, {})
    assert category_ids(params, load()) == resolve_categories(asked.category) == ["dental_clinic", "cafe"]


def test_free_text_is_checked_at_submit_as_the_estimate_checks_it():
    check_categories(None, "Dentists, plumbers")
    with pytest.raises(ApiError) as refused:
        check_categories(None, "zeppelin hangar")
    assert (refused.value.status, refused.value.code) == (422, "unknown_category")
