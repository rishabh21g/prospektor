import pytest

from prospektor.discovery.categories import UnknownCategory
from prospektor.taxonomy.mapping import RELATIONS, load_mapping
from prospektor.taxonomy.resolve import key, resolve_categories
from prospektor.taxonomy.tree import load


def test_a_synonym_is_never_another_categorys_id_or_label():
    """A synonym is looked up first, so one that named another category would hide it."""
    taxonomy = load()
    names = {key(category.label): category.id for category in taxonomy.all()} | {i: i for i in taxonomy.ids()}
    clashes = [
        (word, category.id)
        for category in taxonomy.all()
        for word in category.synonyms
        if names.get(key(word), category.id) != category.id
    ]
    assert clashes == []


def test_the_tree_is_sound():
    taxonomy = load()
    ids = taxonomy.ids()
    assert len(ids) == len(taxonomy.all()) > 2000
    assert all(category.parent is None or category.parent in ids for category in taxonomy.all())
    assert taxonomy.path("general_dentistry") == [
        "health_care", "outpatient_care_facility", "dental_clinic", "general_dentistry",
    ]  # fmt: skip


def test_matching_a_node_includes_its_descendants():
    expanded = load().expand(["dental_clinic"])
    assert {"dental_clinic", "orthodontics", "general_dentistry"} <= set(expanded)
    assert "doctors_office" not in expanded
    assert load().expand(["no_such_category"]) == []


def test_the_deepest_id_is_the_primary_category():
    assert load().deepest(["health_care", "outpatient_care_facility", "dental_clinic"]) == "dental_clinic"
    assert load().deepest([]) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("dentist", ["dental_clinic"]),  # synonym
        ("gp", ["doctors_office", "family_practice"]),  # a synonym of two nodes
        ("Dental clinic", ["dental_clinic"]),  # label
        ("hair salons", ["hair_salon"]),  # trailing s
        ("dentist, lawyer", ["dental_clinic", "attorney_or_law_firm"]),
    ],
)
def test_words_resolve_without_reading_any_region(text, expected):
    assert resolve_categories(text) == expected


def test_a_stem_matches_at_the_start_of_a_word_only():
    assert "plumbing" in resolve_categories("plumber")
    assert "student_union" not in resolve_categories("dent")


def test_an_unknown_word_is_refused_with_suggestions():
    with pytest.raises(UnknownCategory) as error:
        resolve_categories("zzqx")
    assert error.value.term == "zzqx" and len(error.value.suggestions) == 5


@pytest.mark.parametrize("source", ["foursquare_os", "alltheplaces", "foursquare_api", "google_places"])
def test_every_mapping_points_at_a_canonical_id(source):
    entries = load_mapping(source).entries()
    assert entries
    assert [name for name, mapped in entries.items() if mapped.canonical_id not in load()] == []
    assert {mapped.relation for mapped in entries.values()} <= set(RELATIONS)


def test_overture_maps_to_itself():
    mapping = load_mapping("overture")
    hierarchy = ["health_care", "outpatient_care_facility", "dental_clinic"]
    assert mapping.canonical([*hierarchy, "dental_clinic", "not_a_category"]) == hierarchy


def test_a_source_category_maps_to_its_canonical_id():
    assert load_mapping("alltheplaces").canonical(["amenity=dentist", "cuisine=none"]) == ["dental_clinic"]
    assert load_mapping("foursquare_os").canonical(["Health and Medicine > Dentist"]) == ["dental_clinic"]


def test_a_broader_mapping_never_qualifies_a_record():
    mapping = load_mapping("alltheplaces")
    assert mapping.entries()["amenity=clinic"].relation == "broader"
    assert mapping.canonical(["amenity=clinic"]) == []


def test_canonical_ids_translate_back_for_a_live_source():
    assert "amenity=dentist" in load_mapping("alltheplaces").source_categories(["health_care"])
