"""A resolved business as the pipeline's `Lead`, shaped as `local_ports.to_lead` shapes an Overture row."""

from prospektor.core.models import Contact, Lead, SourceRecord
from prospektor.core.normalize import domain_of
from prospektor.resolution.models import ResolvedLead


def _org_scoped(resolved: ResolvedLead) -> set[str]:
    return {member.source for member in resolved.members if member.key_scope == "customer"}


def _supplier(resolved: ResolvedLead, field: str) -> dict[str, Contact]:
    """One contact per value, attributed to the first shared source that supplied it.

    A value is attributed to a customer-key source only when no shared source has it, so purging
    that source removes exactly the values nobody else supplied.
    """
    org_scoped = _org_scoped(resolved)
    seen: dict[str, Contact] = {}
    for value in resolved.contacts:
        if value.field != field:
            continue
        known = seen.get(value.value)
        if known is None or (known.source in org_scoped and value.source not in org_scoped):
            seen[value.value] = Contact(
                value=value.value,
                source=value.source,
                page=value.page_url,
                kind=value.kind,
                fetched=value.fetched_at.isoformat(),
            )
    return seen


def _records(resolved: ResolvedLead) -> list[SourceRecord]:
    return [
        SourceRecord(
            source=member.source,
            record_id=member.source_record_id,
            release=member.release,
            org_scoped=member.key_scope == "customer",
            match_rule=member.match_rule,
            match_score=member.match_score,
            via_source=member.via_source,
        )
        for member in resolved.members
    ]


def to_lead(resolved: ResolvedLead) -> Lead:
    """`id` and `source` are the anchor record's, so `place_key(lead.source, lead.id)` is the lead's place key."""
    primary = resolved.primary
    source, record_id = resolved.anchor
    sites = _supplier(resolved, "website")
    return Lead(
        id=record_id,
        name=primary.name,
        category=primary.category,
        address=primary.address,
        locality=primary.locality,
        postcode=primary.postcode,
        region=primary.region,
        country=primary.country,
        lat=primary.lat,
        lng=primary.lng,
        website=primary.website,
        domain=domain_of(primary.website),
        phones=list(_supplier(resolved, "phone").values()),
        emails=list(_supplier(resolved, "email").values()),
        socials=resolved.socials,
        confidence=resolved.confidence,
        source=source,
        records=_records(resolved),
        website_source=sites[primary.website].source if primary.website in sites else None,
    )
