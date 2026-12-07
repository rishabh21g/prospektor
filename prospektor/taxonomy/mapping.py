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
# Foursquare's labels are paths from the broadest category down.
_PATH = " > "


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
            mapped = (entry for category in source_categories for entry in self._mapped(category))
            found = [entry.canonical_id for entry in mapped if entry.relation != "broader"]
        return sorted(dict.fromkeys(found), key=self._taxonomy.depth)

    def _mapped(self, category: str) -> list[Mapped]:
        """The entry for a source category; for one the file does not list, what it is a kind of.

        `amenity=cafe;restaurant` is each of its values. A Foursquare label is a path, so
        `Dining and Drinking > Restaurant > Italian Restaurant` is a narrower kind of its nearest listed ancestor.
        """
        entry = self._entries.get(category)
        if entry:
            return [entry]
        tag, equals, values = category.partition("=")
        if equals and ";" in values:
            return [found for value in values.split(";") if (found := self._entries.get(f"{tag}={value.strip()}"))]
        parts = category.split(_PATH)
        for depth in range(len(parts) - 1, 0, -1):
            ancestor = self._entries.get(_PATH.join(parts[:depth]))
            if ancestor:
                return [ancestor if ancestor.relation == "broader" else Mapped(ancestor.canonical_id, "narrower")]
        return []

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
