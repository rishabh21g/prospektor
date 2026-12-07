"""Collapse records that describe the same physical business.

Two leads are duplicates when they share both a phone and a domain, or when
they sit within NEAR_KM of each other and share a phone, a domain, or a
near-identical name. The distance guard keeps branches of a chain (same
domain, different suburbs) as separate leads.
"""

import math
from collections import defaultdict
from itertools import combinations

from rapidfuzz import fuzz

from prospektor.core.models import Contact, Lead, borrowed
from prospektor.core.normalize import unique
from prospektor.discovery.geocode import haversine_km

NEAR_KM = 0.25
NAME_SIMILARITY = 90
_CELL_DEG = NEAR_KM / 111.0


def _same_business(a: Lead, b: Lead) -> bool:
    if haversine_km(a.lat, a.lng, b.lat, b.lng) > NEAR_KM:
        return False
    if a.domain and a.domain == b.domain:
        return True
    if {p.value for p in a.phones} & {p.value for p in b.phones}:
        return True
    return fuzz.token_sort_ratio(a.name.lower(), b.name.lower()) >= NAME_SIMILARITY


def _unique_contacts(contacts) -> list[Contact]:
    return list({contact.value: contact for contact in reversed(list(contacts))}.values())[::-1]


def _site_source(best: Lead, with_site: Lead) -> str | None:
    """Who supplied the merged lead's website, when it is not the best lead's own."""
    if best.website or not with_site.website:
        return best.website_source
    return with_site.website_source or with_site.source


def _merge(cluster: list[Lead]) -> Lead:
    # A lead an open source describes leads the merge: its core fields are never a customer-key source's.
    cluster = sorted(cluster, key=lambda lead: (borrowed(lead), -lead.confidence))
    best = cluster[0]
    with_site = next((lead for lead in cluster if lead.website), best)
    return best.model_copy(
        update={
            "website": best.website or with_site.website,
            "website_source": _site_source(best, with_site),
            "records": unique(record for lead in cluster for record in lead.records),
            "domain": best.domain or next((lead.domain for lead in cluster if lead.domain), None),
            "phones": _unique_contacts(p for lead in cluster for p in lead.phones),
            "emails": _unique_contacts(e for lead in cluster for e in lead.emails),
            "socials": unique(s for lead in cluster for s in lead.socials),
        }
    )


def dedupe(leads: list[Lead]) -> list[Lead]:
    if not leads:
        return []
    parent = list(range(len(leads)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        parent[find(i)] = find(j)

    by_phone_and_domain = defaultdict(list)
    for i, lead in enumerate(leads):
        if lead.domain:
            for phone in lead.phones:
                by_phone_and_domain[(phone.value, lead.domain)].append(i)
    for group in by_phone_and_domain.values():
        for i in group[1:]:
            union(group[0], i)

    # Grid of cells at least NEAR_KM wide, so any pair within NEAR_KM falls in
    # the same or an adjacent cell.
    mean_lat = sum(lead.lat for lead in leads) / len(leads)
    lng_cell = _CELL_DEG / max(math.cos(math.radians(mean_lat)), 0.1)
    grid = defaultdict(list)
    for i, lead in enumerate(leads):
        grid[(math.floor(lead.lat / _CELL_DEG), math.floor(lead.lng / lng_cell))].append(i)
    for (row, col), members in grid.items():
        for i, j in combinations(members, 2):
            if _same_business(leads[i], leads[j]):
                union(i, j)
        # Half of the 8 neighbours; the other half is covered from the other side.
        for d_row, d_col in ((0, 1), (1, -1), (1, 0), (1, 1)):
            for j in grid.get((row + d_row, col + d_col), ()):
                for i in members:
                    if _same_business(leads[i], leads[j]):
                        union(i, j)

    clusters = defaultdict(list)
    for i, lead in enumerate(leads):
        clusters[find(i)].append(lead)
    return [_merge(cluster) for cluster in clusters.values()]
