"""A source's categories to canonical ids, from `data/mappings/<source>.csv`."""

import csv
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources

from prospektor.taxonomy.tree import Taxonomy, load

RELATIONS = ("exact", "narrower", "broader")
# Overture's names are the canonical ids, so it has no file.
IDENTITY = frozenset({"overture"})
# Sources that share another's vocabulary.
SHARED_FILE = {"foursquare_api": "foursquare_os"}


@dataclass(frozen=True)
class Mapped:
    canonical_id: str
    relation: str


class SourceMapping:
    def __init__(self, source: str, entries: dict[str, Mapped], taxonomy: Taxonomy):
        self.source = source
        self._entries = entries
        self._taxonomy = taxonomy

    def entries(self) -> dict[str, Mapped]:
        return dict(self._entries)

    def canonical(self, source_categories: list[str]) -> list[str]:
        """Canonical ids for a record, broadest first.

        A `broader` mapping never qualifies a record for a search, so it contributes nothing here.
        """
        if self.source in IDENTITY:
            found = [category for category in source_categories if category in self._taxonomy]
        else:
            mapped = (self._entries.get(category) for category in source_categories)
            found = [entry.canonical_id for entry in mapped if entry and entry.relation != "broader"]
        return sorted(dict.fromkeys(found), key=self._taxonomy.depth)

    def source_categories(self, canonical_ids: list[str]) -> list[str]:
        """The reverse, for a live source that must be asked in its own vocabulary."""
        wanted = set(self._taxonomy.expand(canonical_ids))
        if self.source in IDENTITY:
            return sorted(wanted)
        return sorted(category for category, entry in self._entries.items() if entry.canonical_id in wanted)


@lru_cache
def load_mapping(source: str) -> SourceMapping:
    taxonomy = load()
    if source in IDENTITY:
        return SourceMapping(source, {}, taxonomy)
    name = f"{SHARED_FILE.get(source, source)}.csv"
    text = resources.files("prospektor.taxonomy").joinpath("data", "mappings", name).read_text(encoding="utf-8")
    entries = {
        row["source_category"]: Mapped(row["canonical_id"], row["relation"])
        for row in csv.DictReader(text.splitlines())
    }
    return SourceMapping(source, entries, taxonomy)
