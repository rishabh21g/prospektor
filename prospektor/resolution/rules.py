"""Whether two records are the same business: rules R1-R6 and vetoes V1-V5."""

from dataclasses import dataclass

from rapidfuzz import fuzz

from prospektor.discovery.geocode import haversine_km
from prospektor.resolution.config import Thresholds
from prospektor.resolution.keys import Entry, is_generic

SCORES = {"R1": 1.00, "R2": 0.98, "R3": 0.95, "R4": 0.92, "R5": 0.85, "R6": 0.85}
# Rules that rest on a shared identifier. Only these survive the re-clustering of an over-wide cluster.
STRONG = frozenset({"R1", "R2", "R3", "R4"})


@dataclass(frozen=True)
class Match:
    rule: str
    score: float


def distance_km(a: Entry, b: Entry) -> float | None:
    if a.record.lat is None or b.record.lat is None or a.record.lng is None or b.record.lng is None:
        return None
    return haversine_km(a.record.lat, a.record.lng, b.record.lat, b.record.lng)


def name_similarity(a: Entry, b: Entry) -> float:
    """The plain token-sort comparison, and the same with legal forms and punctuation removed; the kinder of the two."""
    return max(fuzz.token_sort_ratio(a.lowered, b.lowered), fuzz.token_sort_ratio(a.name_key, b.name_key))


def vetoed(a: Entry, b: Entry) -> str | None:
    """A reason the two can never be one business, whatever they share."""
    one, two = a.record, b.record
    if one.legal and two.legal and one.legal.scheme == two.legal.scheme and one.legal.id != two.legal.id:
        return "V1"
    if (
        one.source == two.source == "alltheplaces"
        and one.source_dataset
        and one.source_dataset == two.source_dataset
        and one.source_ref != two.source_ref
    ):
        return "V4"  # the brand's own locator lists them as two locations
    if one.branch and two.branch and one.branch.strip().lower() != two.branch.strip().lower():
        return "V5"
    return None


def _name_vetoed(a: Entry, b: Entry) -> bool:
    # V2: similar names, entirely different contact details.
    different_sites = bool(a.domain and b.domain and a.domain != b.domain)
    different_phones = bool(a.phones and b.phones and not a.phones & b.phones)
    # V3: a name that is only a category word.
    return (different_sites and different_phones) or is_generic(a.name_key) or is_generic(b.name_key)


def match(a: Entry, b: Entry, thresholds: Thresholds) -> Match | None:
    """The first rule that holds, or None."""

    def found(rule: str) -> Match:
        return Match(rule, SCORES[rule])

    if a.key == b.key:
        return found("R1")
    if vetoed(a, b):
        return None
    distance = distance_km(a, b)
    shared_phone = bool(a.phones & b.phones)
    shared_domain = bool(a.domain and a.domain == b.domain)
    near = distance is not None and a.pinned and b.pinned and distance <= thresholds.near_km
    if shared_phone and shared_domain:
        # One business geocoded twice, but not a chain's branches under one switchboard number.
        unpinned = not (a.pinned and b.pinned)
        if unpinned or (distance is not None and distance <= thresholds.far_km):
            return found("R2")
    if near and shared_domain:
        return found("R3")
    if near and shared_phone:
        return found("R4")
    if near and name_similarity(a, b) >= thresholds.name_similarity and not _name_vetoed(a, b):
        return found("R5")
    if a.addr_key and a.addr_key == b.addr_key and name_similarity(a, b) >= thresholds.address_name_similarity:
        return found("R6")
    return None
