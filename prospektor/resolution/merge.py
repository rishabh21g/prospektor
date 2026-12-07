"""One cluster to one lead: which source supplies each field, and how sure we are."""

from collections import Counter
from datetime import date

from prospektor.core.ids import place_key
from prospektor.core.normalize import domain_of
from prospektor.resolution.config import CORROBORATION, DEFAULT_PRIOR, IDENTITY, PRIOR, rank
from prospektor.resolution.keys import Entry
from prospektor.resolution.models import Contact, Member, PrimaryFields, ResolvedLead
from prospektor.resolution.rules import Match
from prospektor.sources.record import ContactValue, PlaceRecord
from prospektor.taxonomy.tree import load

_FIELDS = (("website", "websites"), ("phone", "phones"), ("email", "emails"))


def _confidence(record: PlaceRecord) -> float:
    if record.source_confidence is not None:
        return record.source_confidence
    return PRIOR.get(record.source, DEFAULT_PRIOR)


def by_precedence(cluster: list[Entry]) -> list[Entry]:
    """Best source first; within a source, a searched-for record before a companion, then the surest:
    the local pipeline's order."""
    return sorted(
        cluster,
        key=lambda e: (rank(e.record.source), not e.is_candidate, -_confidence(e.record), e.record.source_record_id),
    )


def anchor_of(cluster: list[Entry]) -> PlaceRecord:
    """The record whose id is the business's identity: shared-scope first, then the identity order.

    For a business only Overture knows, this is the record the local pipeline keeps (the surest one in the searched
    categories), so its key does not change.
    """
    shared = [e for e in cluster if e.record.data_scope == "shared"] or cluster
    return min(
        shared,
        key=lambda e: (
            rank(e.record.source, IDENTITY),
            not e.is_candidate,
            -_confidence(e.record),
            e.record.source_record_id,
        ),
    ).record


def cluster_confidence(cluster: list[Entry]) -> float:
    """The best member's score, plus a bonus for each further independent source that lists the business."""
    base = max(_confidence(e.record) for e in cluster)
    independent = len({e.origin for e in cluster})
    return min(1.0, base + CORROBORATION * (independent - 1))


def _status(ordered: list[Entry]) -> str:
    """Dated evidence wins by date, and the better source wins a tie. `unknown` is no evidence at all."""

    def when(record: PlaceRecord) -> date:
        return record.closed_on or record.source_updated_on or record.fetched_at

    stated = [e.record for e in ordered if e.record.operating_status != "unknown"]
    if not stated:
        return "unknown"
    return max(stated, key=lambda record: (when(record), -rank(record.source))).operating_status


def _field_values(ordered: list[Entry], field: str, attribute: str) -> list[Contact]:
    seen: dict[tuple[str, str], ContactValue] = {}
    for item in ordered:
        for value in getattr(item.record, attribute):
            seen.setdefault((value.value, value.source), value)
    sources = Counter(value for value, _ in seen)
    first = {value: position for position, (value, _) in reversed(list(enumerate(seen)))}

    def order(key: tuple[str, str]) -> tuple:
        value = key[0]
        # A website on the business's own domain goes before a social or directory page (the local pipeline's `to_lead`).
        shared_host = field == "website" and domain_of(value) is None
        return shared_host, -sources[value], first[value]

    return [Contact(field=field, **seen[key].model_dump()) for key in sorted(seen, key=order)]


def _contacts(ordered: list[Entry]) -> list[Contact]:
    """Every value of every member, one row per (value, source), a field's most-attested value first."""
    return [row for field, attribute in _FIELDS for row in _field_values(ordered, field, attribute)]


def _categories(ordered: list[Entry]) -> tuple[str | None, list[str]]:
    """Every member's canonical ids; the primary is the most specific one a searched-for record carries."""
    taxonomy = load()
    every = list(dict.fromkeys(cid for e in ordered for cid in e.record.category_ids))
    named = [cid for e in ordered if e.is_candidate for cid in e.record.category_ids] or every
    primary = taxonomy.deepest(named)
    if primary is None:
        primary = next((c for e in ordered for c in reversed(e.record.source_categories)), None)
    return primary, every


def _only_through(cluster: list[Entry]) -> str | None:
    """The org-scoped source whose records alone matched the search, when no shared record did.

    The shared records of such a cluster are in the result only because that source found the
    business, so they are tagged with it and leave with it.
    """
    candidates = [e.record for e in cluster if e.is_candidate]
    if not candidates or any(record.data_scope == "shared" for record in candidates):
        return None
    return min(record.source for record in candidates)


def _members(ordered: list[Entry], evidence: dict[tuple[str, str], Match], via: str | None) -> list[Member]:
    return [
        Member(
            source=e.record.source,
            source_record_id=e.record.source_record_id,
            release=e.record.release,
            key_scope="customer" if e.record.data_scope == "org" else "platform",
            match_rule=evidence[e.key].rule if e.key in evidence else None,
            match_score=evidence[e.key].score if e.key in evidence else None,
            via_source=via if e.record.data_scope == "shared" else None,
        )
        for e in ordered
    ]


def _website(contacts: list[Contact], org_scoped: set[str]) -> str | None:
    """The first website a shared source supplied; one only a customer-key source knows comes after."""
    sites = [c for c in contacts if c.field == "website"]
    shared = next((c.value for c in sites if c.source not in org_scoped), None)
    return shared or next((c.value for c in sites), None)


def merge(cluster: list[Entry], evidence: dict[tuple[str, str], Match]) -> ResolvedLead:
    ordered = by_precedence(cluster)
    # A business a shared source describes is described by it: a customer-key record adds values
    # and never the core fields, so purging that source leaves the lead whole.
    describing = [e for e in ordered if e.record.data_scope == "shared"] or ordered
    storefronts = [e.record for e in describing if e.record.record_kind == "storefront"] or [describing[0].record]
    named = storefronts[0]
    # Address parts are never mixed between sources.
    addressed = next((r for r in storefronts if r.address.postcode), named)
    located = [r for r in storefronts if r.lat is not None and r.lng is not None]
    pinned = next((r for r in located if r.geo_precision == "point"), next(iter(located), named))
    contacts = _contacts(ordered)
    category, categories = _categories(describing)
    anchor = anchor_of(cluster)
    org_scoped = {e.record.source for e in cluster if e.record.data_scope == "org"}
    return ResolvedLead(
        place_key=place_key(anchor.source, anchor.source_record_id),
        anchor=(anchor.source, anchor.source_record_id),
        members=_members(ordered, evidence, _only_through(cluster)),
        contacts=contacts,
        socials=list(dict.fromkeys(s for e in ordered for s in e.record.socials if s)),
        primary=PrimaryFields(
            name=named.name,
            address=addressed.address.freeform,
            locality=addressed.address.locality,
            postcode=addressed.address.postcode,
            region=addressed.address.region,
            country=addressed.address.country,
            lat=pinned.lat,
            lng=pinned.lng,
            website=_website(contacts, org_scoped),
            category=category,
            categories=categories,
            operating_status=_status(ordered),
        ),
        confidence=cluster_confidence(cluster),
        chain_key=next((r.brand_wikidata for r in (e.record for e in ordered) if r.brand_wikidata), None),
        legal=next((e.record.legal for e in ordered if e.record.legal), None),
    )
