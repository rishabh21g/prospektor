"""Map what a user types ("dentist") to Overture category names ("dental_clinic").

Overture's names are the canonical ids (`prospektor/taxonomy/`), so local mode resolves with the
server's resolver; the region's own names are accepted as well, for a name a newer Overture release
has and the taxonomy does not yet.
"""

from collections.abc import Iterable

from prospektor.taxonomy import resolve
from prospektor.taxonomy.resolve import UnknownCategory

__all__ = ["UnknownCategory", "resolve_categories"]


def resolve_categories(text: str, vocabulary: Iterable[str]) -> list[str]:
    """Resolve a comma-separated list of terms. Raises UnknownCategory for a term nothing matches."""
    return resolve.resolve_categories(text, also=frozenset(vocabulary))
