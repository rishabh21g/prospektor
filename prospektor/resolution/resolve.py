"""Records from every source for one search, to leads. Pure and deterministic, so a resumed task repeats it exactly."""

import logging
from collections import Counter
from dataclasses import replace
from itertools import combinations
from statistics import median

from rapidfuzz import fuzz

from prospektor.core.normalize import domain_of
from prospektor.resolution import cluster as clustering
from prospektor.resolution.config import Thresholds
from prospektor.resolution.keys import Entry, entry
from prospektor.resolution.merge import merge
from prospektor.resolution.models import ResolvedLead
from prospektor.resolution.rules import Match
from prospektor.sources.record import PlaceRecord

# A domain on this many leads of one result is a chain's, when no brand id says so.
CHAIN_MIN_LEADS = 3
# Names compared when judging a domain; enough to tell a chain from a directory.
_SHARED_HOST_SAMPLE = 30

logger = logging.getLogger(__name__)


def _entries(candidates: list[PlaceRecord], companions: list[PlaceRecord]) -> list[Entry]:
    """Each record once (a candidate wins over its companion copy), in an order that never varies."""
    by_key: dict[tuple[str, str], Entry] = {}
    for is_candidate, records in ((True, candidates), (False, companions)):
        for record in records:
            by_key.setdefault((record.source, record.source_record_id), entry(record, is_candidate))
    return sorted(by_key.values(), key=lambda item: item.order)


def shared_hosts(entries: list[Entry], thresholds: Thresholds) -> set[str]:
    """Domains that many unlike-named candidates of this search list: a directory, a booking platform.

    A chain is the other reason many records share a domain; its names are alike, or it has a brand id.
    """
    by_domain: dict[str, list[Entry]] = {}
    for item in entries:
        if item.is_candidate and item.domain:
            by_domain.setdefault(item.domain, []).append(item)
    found = set()
    for domain, members in by_domain.items():
        if len(members) < thresholds.shared_host_min_leads or any(m.record.brand_wikidata for m in members):
            continue
        sample = members[:_SHARED_HOST_SAMPLE]
        alike = [fuzz.token_sort_ratio(a.name_key, b.name_key) for a, b in combinations(sample, 2)]
        if median(alike) < thresholds.shared_host_name_similarity:
            found.add(domain)
    return found


def _evidence(found: list[clustering.Edge], entries: list[Entry], group: set[int]) -> dict[tuple[str, str], Match]:
    """For each member, the strongest rule that links it to another member of its own cluster."""
    best: dict[tuple[str, str], Match] = {}
    for i, j, matched in found:
        if i in group and j in group:
            for index in (i, j):
                key = entries[index].key
                if key not in best or matched.score > best[key].score:
                    best[key] = matched
    return best


def _with_chain_keys(leads: list[ResolvedLead]) -> list[ResolvedLead]:
    """A domain shared by several leads groups them as a chain. It never merges them."""
    domains = Counter(domain for lead in leads if (domain := domain_of(lead.primary.website)))
    return [
        lead
        if lead.chain_key or domains[domain_of(lead.primary.website)] < CHAIN_MIN_LEADS
        else lead.model_copy(update={"chain_key": domain_of(lead.primary.website)})
        for lead in leads
    ]


def resolve(
    candidates: list[PlaceRecord],
    companions: list[PlaceRecord] = (),
    thresholds: Thresholds | None = None,
) -> list[ResolvedLead]:
    """One lead per business, with every member record and every value attributed to its source.

    A cluster with no candidate in it is discarded, and one that resolves as permanently closed is dropped.
    """
    thresholds = thresholds or Thresholds.from_env()
    entries = _entries(list(candidates), list(companions))
    shared = shared_hosts(entries, thresholds)
    if shared:
        # Logged so a person can add the recurring ones to SHARED_HOSTS.
        logger.info("domains treated as shared hosts for this search: %s", sorted(shared))
        entries = [replace(item, domain=None) if item.domain in shared else item for item in entries]
    found = clustering.edges(entries, thresholds)
    leads = []
    for group in clustering.clusters(entries, found, thresholds):
        members = [entries[i] for i in group]
        if not any(member.is_candidate for member in members):
            continue
        lead = merge(members, _evidence(found, entries, set(group)))
        if lead.primary.operating_status != "permanently_closed":
            leads.append(lead)
    return _with_chain_keys(sorted(leads, key=lambda lead: lead.place_key))
