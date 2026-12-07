"""What a user types ("Dentists", "cafe, coffee shop") to canonical category ids, before any data is read.

The one resolver: the plan stage (local mode and the server alike), the API's estimate, its submit
check and its suggestions all use it, so a word resolves to the same categories everywhere.
"""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from rapidfuzz import process

from prospektor.taxonomy.tree import Taxonomy, load

How = Literal["alias", "exact", "stem"]

# Joining words that may split one term into several ("restaurants & bars"), tried only when the
# whole term matches nothing, so a label such as "arts and entertainment" stays one category.
_JOINS = re.compile(r"\s*(?:&|\+|/|;|\band\b)\s*")
# Words that only say "a business that does it" ("roofing contractors", "dentist clinic").
_GENERIC = frozenset(
    "agency agencies business businesses clinic clinics company companies contractor contractors firm firms "
    "office offices practice practices provider providers service services shop shops specialist specialists".split()
)


class UnknownCategory(Exception):
    def __init__(self, term: str, suggestions: list[str]):
        self.term = term
        self.suggestions = suggestions
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        super().__init__(f"No category matches {term!r}.{hint}")


def key(term: str) -> str:
    """Lower case, accents folded, `&` as "and", every run of other characters one underscore: "Café" -> "cafe"."""
    folded = unicodedata.normalize("NFKD", term.replace("&", " and ")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "_", folded.lower()).strip("_")


def singular(word: str) -> str:
    if len(word) <= 3 or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies"):
        return f"{word[:-3]}y"
    if word.endswith(("ches", "shes", "sses", "xes", "zes")):
        return word[:-2]
    return word[:-1] if word.endswith("s") else word


def _forms(term_key: str) -> list[str]:
    """The key, then with its last word singular, then with every word singular."""
    words = term_key.split("_")
    last = [*words[:-1], singular(words[-1])]
    every = [singular(word) for word in words]
    return list(dict.fromkeys("_".join(form) for form in (words, last, every)))


@dataclass(frozen=True)
class _Index:
    synonyms: dict[str, list[str]]
    labels: dict[str, str]
    ids: frozenset[str]


@lru_cache(maxsize=4)
def _index_of(taxonomy: Taxonomy) -> _Index:
    synonyms: dict[str, list[str]] = {}
    labels: dict[str, str] = {}
    for category in taxonomy.all():
        labels.setdefault(key(category.label), category.id)
        for word in category.synonyms:
            synonyms.setdefault(key(word), []).append(category.id)
    return _Index(synonyms, labels, frozenset(taxonomy.ids()))


def _exact(term_key: str, index: _Index, also: frozenset[str]) -> tuple[list[str], How] | None:
    for form in _forms(term_key):
        if form in index.synonyms:
            return index.synonyms[form], "alias"
        if form in index.ids:
            return [form], "exact"
        if form in index.labels:
            return [index.labels[form]], "exact"
        if form in also:
            return [form], "exact"
    return None


def _without_generic_words(term_key: str) -> str:
    words = [word for word in term_key.split("_") if word not in _GENERIC]
    return "_".join(words)


def _stem(term_key: str, names: set[str]) -> list[str]:
    # "plumber" -> stem "plumb" -> "plumbing"; matched at the start of a word only,
    # so "dent" style stems cannot hit "student_union".
    stem = term_key[: max(4, len(term_key) - 2)]
    return sorted(name for name in names if name.startswith(stem) or f"_{stem}" in name)


def match(term: str, taxonomy: Taxonomy | None = None, also: frozenset[str] = frozenset()) -> tuple[list[str], How]:
    """One term's categories and how they were found. Raises UnknownCategory.

    `also` are names a local extract holds that the taxonomy does not (a newer Overture release).
    """
    taxonomy = taxonomy or load()
    index = _index_of(taxonomy)
    term_key = key(term)
    found = _exact(term_key, index, also)
    if found:
        return found
    parts = [part for part in _JOINS.split(term.lower()) if part.strip()]
    if len(parts) > 1:
        try:
            ids = [category for part in parts for category in match(part, taxonomy, also)[0]]
            return list(dict.fromkeys(ids)), "exact"
        except UnknownCategory:
            pass
    plain = _without_generic_words(term_key)
    if plain and plain != term_key and (found := _exact(plain, index, also)):
        return found
    names = set(index.ids) | set(also)
    for form in _forms(plain or term_key):
        if stems := _stem(form, names):
            return stems, "stem"
    suggestions = [name for name, _, _ in process.extract(term_key, sorted(names), limit=5)]
    raise UnknownCategory(term, suggestions)


def resolve_categories(text: str, taxonomy: Taxonomy | None = None, *, also: frozenset[str] = frozenset()) -> list[str]:
    """Resolve a comma-separated list of terms. Raises UnknownCategory for a term nothing matches."""
    names: list[str] = []
    for term in text.split(","):
        if term.strip():
            names.extend(match(term, taxonomy, also)[0])
    return list(dict.fromkeys(names))
