"""The canonical category tree, read from `data/categories.csv`.

Seeded from every `taxonomy.hierarchy` path in Overture release 2026-09-23.1, so Overture's own
names are canonical ids and its mapping is the identity. An id is never renamed.
"""

import csv
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources


@dataclass(frozen=True)
class Category:
    id: str
    parent: str | None
    label: str
    synonyms: tuple[str, ...]


class Taxonomy:
    def __init__(self, categories: list[Category], version: str):
        self.version = version
        self._by_id = {category.id: category for category in categories}
        self._children: defaultdict[str, list[str]] = defaultdict(list)
        for category in categories:
            if category.parent:
                self._children[category.parent].append(category.id)

    def __contains__(self, category_id: str) -> bool:
        return category_id in self._by_id

    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, category_id: str) -> Category:
        return self._by_id[category_id]

    def ids(self) -> set[str]:
        return set(self._by_id)

    def all(self) -> list[Category]:
        return list(self._by_id.values())

    def path(self, category_id: str) -> list[str]:
        """The id's ancestors and itself, broadest first: the shape of Overture's `taxonomy.hierarchy`."""
        path = [category_id]
        while (parent := self._by_id[path[-1]].parent) and parent not in path:
            path.append(parent)
        return path[::-1]

    def depth(self, category_id: str) -> int:
        return len(self.path(category_id))

    def expand(self, category_ids: list[str]) -> list[str]:
        """The ids and everything beneath them: matching a node includes its descendants."""
        seen: dict[str, None] = {}
        queue = [category_id for category_id in category_ids if category_id in self._by_id]
        while queue:
            category_id = queue.pop()
            if category_id not in seen:
                seen[category_id] = None
                queue.extend(self._children[category_id])
        return sorted(seen)

    def deepest(self, category_ids: list[str]) -> str | None:
        """The most specific of the ids; the later one wins a tie."""
        known = [category_id for category_id in category_ids if category_id in self._by_id]
        return max(reversed(known), key=self.depth, default=None)


def _data(name: str) -> str:
    return resources.files("prospektor.taxonomy").joinpath("data", name).read_text(encoding="utf-8")


@lru_cache
def load() -> Taxonomy:
    rows = csv.DictReader(_data("categories.csv").splitlines())
    categories = [
        Category(
            id=row["id"],
            parent=row["parent"] or None,
            label=row["label"],
            synonyms=tuple(word for word in row["synonyms"].split("|") if word),
        )
        for row in rows
    ]
    return Taxonomy(categories, _data("version.txt").strip())
