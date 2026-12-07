import pytest

from prospektor.discovery.categories import UnknownCategory, resolve_categories

VOCABULARY = {
    "dental_clinic",
    "general_dentistry",
    "student_union",
    "plumbing",
    "physical_therapy",
    "hair_salon",
    "restaurant",
    "italian_restaurant",
    "attorney_or_law_firm",
}


def test_alias():
    assert resolve_categories("dentist", VOCABULARY) == ["dental_clinic"]
    assert resolve_categories("Lawyer", VOCABULARY) == ["attorney_or_law_firm"]


def test_exact_name_and_plural():
    assert resolve_categories("hair salon", VOCABULARY) == ["hair_salon"]
    assert resolve_categories("restaurants", VOCABULARY) == ["restaurant"]


def test_stem_matches_word_starts_only():
    assert resolve_categories("plumber", VOCABULARY) == ["plumbing"]
    assert "student_union" not in resolve_categories("dentistry", VOCABULARY)


def test_several_terms():
    assert resolve_categories("dentist, physio", VOCABULARY) == ["dental_clinic", "physical_therapy"]


def test_unknown_category_suggests_alternatives():
    with pytest.raises(UnknownCategory) as error:
        resolve_categories("zzzz", VOCABULARY)
    assert error.value.suggestions
