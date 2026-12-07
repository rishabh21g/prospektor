"""What a second source changes, and which merges a person should look at.

The threshold check: run this on real candidates of two sources for one town.
"""

from collections import Counter
from itertools import combinations

from pydantic import BaseModel
from rapidfuzz import fuzz

from prospektor.resolution.config import Thresholds
from prospektor.resolution.keys import entry
from prospektor.resolution.models import ResolvedLead
from prospektor.resolution.resolve import resolve
from prospektor.resolution.rules import distance_km
from prospektor.sources.record import PlaceRecord

# A merge of two names less alike than this deserves a look.
SUSPICIOUS_NAME_SIMILARITY = 60


class SuspiciousMerge(BaseModel):
    place_key: str
    names: list[str]
    sources: list[str]
    rules: list[str]
    span_km: float
    reasons: list[str]


class Evaluation(BaseModel):
    records: dict[str, int]  # source -> candidate records
    alone: dict[str, int]  # source -> businesses when it is the only source
    unique: int  # businesses with every source together
    cross_source: int  # businesses more than one source lists
    only: dict[str, int]  # source -> businesses no other source lists
    merges: dict[str, int]  # rule -> members it joined
    suspicious: list[SuspiciousMerge]


def _suspicion(lead: ResolvedLead, records: dict[tuple[str, str], PlaceRecord], thresholds: Thresholds):
    members = [entry(records[(m.source, m.source_record_id)], True) for m in lead.members]
    if len(members) < 2:
        return None
    rules = sorted({m.match_rule for m in lead.members if m.match_rule})
    span = max((distance_km(a, b) or 0.0 for a, b in combinations(members, 2)), default=0.0)
    alike = min(fuzz.token_sort_ratio(a.name_key, b.name_key) for a, b in combinations(members, 2))
    domains = {m.domain for m in members if m.domain}
    reasons = []
    if alike < SUSPICIOUS_NAME_SIMILARITY:
        reasons.append(f"names only {alike:.0f}% alike")
    if span > thresholds.near_km:
        reasons.append(f"members {span:.2f} km apart")
    if len(domains) > 1:
        reasons.append("different websites")
    if rules and set(rules) <= {"R5", "R6"}:
        reasons.append("joined by name alone")
    if len(reasons) < 2 and not (reasons and alike < SUSPICIOUS_NAME_SIMILARITY):
        return None
    return SuspiciousMerge(
        place_key=lead.place_key,
        names=[m.record.name for m in members],
        sources=[m.record.source for m in members],
        rules=rules,
        span_km=round(span, 3),
        reasons=reasons,
    )


def evaluate(
    candidates: dict[str, list[PlaceRecord]],
    companions: list[PlaceRecord] = (),
    thresholds: Thresholds | None = None,
) -> Evaluation:
    """`candidates` is each source's records for the same box and categories; `companions` as in `resolve`."""
    thresholds = thresholds or Thresholds()
    everything = [record for records in candidates.values() for record in records]
    by_key = {(r.source, r.source_record_id): r for r in [*everything, *companions]}
    together = resolve(everything, list(companions), thresholds)
    sources = [{member.source for member in lead.members} for lead in together]
    suspicious = [found for lead in together if (found := _suspicion(lead, by_key, thresholds))]
    return Evaluation(
        records={source: len(records) for source, records in candidates.items()},
        alone={source: len(resolve(records, [], thresholds)) for source, records in candidates.items()},
        unique=len(together),
        cross_source=sum(1 for found in sources if len(found) > 1),
        only={source: sum(1 for found in sources if found == {source}) for source in candidates},
        merges=dict(Counter(m.match_rule for lead in together for m in lead.members if m.match_rule)),
        suspicious=suspicious,
    )
