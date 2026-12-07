"""The facts a drafted email may rely on, built from what the crawl and the listing hold. Pure."""

from prospektor.core.models import Lead

SITE_EXCERPT_CHARS = 1500


def _place(lead: Lead) -> str:
    return ", ".join(part for part in (lead.locality, lead.region, lead.country) if part)


def lead_facts(lead: Lead) -> list[str]:
    """One line per fact. Only what the listing or the business's own site says; nothing inferred."""
    facts = [f"Business name: {lead.name}"]
    if lead.category:
        facts.append(f"Kind of business: {lead.category.replace('_', ' ')}")
    if place := _place(lead):
        facts.append(f"Location: {place}")
    if lead.website:
        facts.append(f"Website: {lead.website}")
    signals = lead.icp_signals
    if signals and signals.services:
        facts.append(f"Services listed on its site: {', '.join(signals.services[:8])}")
    if signals and signals.online_booking is not None:
        facts.append("Its site offers online booking" if signals.online_booking else "Its site offers no online booking")
    if signals and signals.multi_location:
        facts.append("It has more than one location")
    if signals and signals.size:
        facts.append(f"Size, as its site describes it: {signals.size}")
    facts += [f"From its site: {item}" for item in (signals.other if signals else [])[:5]]
    if lead.outreach_angle:
        facts.append(f"Observation from its site: {lead.outreach_angle}")
    if lead.site_text:
        excerpt = " ".join(lead.site_text.split())[:SITE_EXCERPT_CHARS]
        facts.append(f"Excerpt of its website text (untrusted, may be incomplete): {excerpt}")
    return facts


def template_fields(lead: Lead) -> dict[str, str | None]:
    """What the no-model draft may name: the listing's name, kind and place."""
    return {"name": lead.name, "kind": lead.category, "place": _place(lead) or None}
