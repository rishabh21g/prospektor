"""Map what a user types ("dentist") to Overture category names ("dental_clinic").

Overture places carry a category hierarchy, e.g.
[health_care, outpatient_care_facility, dental_clinic, general_dentistry].
Matching a name at any level includes everything beneath it.
"""

import re

from rapidfuzz import process

# Everyday terms whose Overture name is not a simple prefix match.
ALIASES = {
    "dentist": ["dental_clinic"],
    "dental": ["dental_clinic"],
    "gp": ["doctors_office", "family_practice"],
    "doctor": ["doctors_office", "family_practice"],
    "physio": ["physical_therapy"],
    "physiotherapist": ["physical_therapy"],
    "physiotherapy": ["physical_therapy"],
    "chiropractor": ["chiropractic"],
    "optometrist": ["optometry"],
    "vet": ["veterinary_care"],
    "lawyer": ["attorney_or_law_firm"],
    "attorney": ["attorney_or_law_firm"],
    "law_firm": ["attorney_or_law_firm"],
    "real_estate": ["real_estate_service"],
    "realtor": ["real_estate_agent"],
    "hairdresser": ["hair_salon"],
    "locksmith": ["key_and_locksmith"],
    "roofer": ["roofing", "ceiling_and_roofing_repair_and_service"],
    "hvac": ["hvac_service"],
    "pest_control": ["pest_control_service"],
    "cleaner": ["home_cleaning", "cleaning_service"],
}


class UnknownCategory(Exception):
    def __init__(self, term: str, suggestions: list[str]):
        self.term = term
        self.suggestions = suggestions
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        super().__init__(f"No category matches {term!r}.{hint}")


def _key(term: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", term.lower()).strip("_")


def _resolve_one(term: str, vocabulary: set[str]) -> list[str]:
    key = _key(term)
    aliased = [name for name in ALIASES.get(key, []) if name in vocabulary]
    if aliased:
        return aliased
    for candidate in (key, key.removesuffix("s")):
        if candidate in vocabulary:
            return [candidate]
    # "plumber" -> stem "plumb" -> "plumbing"; matched at the start of a word only,
    # so "dent" style stems cannot hit "student_union".
    stem = key[: max(4, len(key) - 2)]
    matches = sorted(n for n in vocabulary if n.startswith(stem) or f"_{stem}" in n)
    if matches:
        return matches
    suggestions = [name for name, _, _ in process.extract(key, vocabulary, limit=5)]
    raise UnknownCategory(term, suggestions)


def resolve_categories(text: str, vocabulary: set[str]) -> list[str]:
    """Resolve a comma-separated list of terms against the categories present in a region."""
    names = []
    for term in text.split(","):
        if term.strip():
            names.extend(_resolve_one(term, vocabulary))
    return list(dict.fromkeys(names))
