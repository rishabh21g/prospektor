"""What a user types ("dentist") to canonical category ids, before any data is read.

The successor of `prospektor/discovery/categories.py`: the same four steps and the same exception,
against the whole canonical vocabulary, so a word resolves the same way in every region.
"""

from rapidfuzz import process

from prospektor.discovery.categories import UnknownCategory, _key
from prospektor.taxonomy.tree import Taxonomy, load


def _index(taxonomy: Taxonomy) -> tuple[dict[str, list[str]], dict[str, str]]:
    synonyms: dict[str, list[str]] = {}
    labels: dict[str, str] = {}
    for category in taxonomy.all():
        labels.setdefault(_key(category.label), category.id)
        for word in category.synonyms:
            synonyms.setdefault(_key(word), []).append(category.id)
    return synonyms, labels


def _resolve_one(term: str, taxonomy: Taxonomy) -> list[str]:
    key = _key(term)
    synonyms, labels = _index(taxonomy)
    if key in synonyms:
        return synonyms[key]
    for candidate in (key, key.removesuffix("s")):
        if candidate in taxonomy:
            return [candidate]
        if candidate in labels:
            return [labels[candidate]]
    # "plumber" -> stem "plumb" -> "plumbing"; matched at the start of a word only,
    # so "dent" style stems cannot hit "student_union".
    stem = key[: max(4, len(key) - 2)]
    matches = sorted(name for name in taxonomy.ids() if name.startswith(stem) or f"_{stem}" in name)
    if matches:
        return matches
    suggestions = [name for name, _, _ in process.extract(key, taxonomy.ids(), limit=5)]
    raise UnknownCategory(term, suggestions)


def resolve_categories(text: str, taxonomy: Taxonomy | None = None) -> list[str]:
    """Resolve a comma-separated list of terms. Raises UnknownCategory for a term nothing matches."""
    taxonomy = taxonomy or load()
    names: list[str] = []
    for term in text.split(","):
        if term.strip():
            names.extend(_resolve_one(term, taxonomy))
    return list(dict.fromkeys(names))
