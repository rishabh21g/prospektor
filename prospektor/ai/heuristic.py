"""A deterministic ICP score: the baseline when no model is configured, and the fallback when one fails. Pure."""

import re

from pydantic import BaseModel, Field

from prospektor.core.emails import email_kind
from prospektor.core.models import Lead

_WORD = re.compile(r"[a-z]+")
_STOP = frozenset({
    "and", "the", "for", "with", "that", "their", "this", "from", "have", "more", "than", "only", "into",
    "near", "which", "who", "what", "when", "they", "them", "business", "businesses", "company",
    "companies", "local", "small", "large", "shop", "shops", "service", "services", "offer", "offers",
    "customer", "customers", "clinic", "clinics", "practice", "practices",
})  # fmt: skip
_STEM = 4  # "dentist" and "dental" share "dent"
_SITE_TERM_POINTS, _SITE_TERM_CAP = 3, 15


class HeuristicScore(BaseModel):
    score: int = Field(ge=0, le=100)
    reasons: list[str] = Field(min_length=1, max_length=4)


def _stems(text: str | None) -> set[str]:
    return {word[:_STEM] for word in _WORD.findall((text or "").lower().replace("_", " ")) if len(word) > 3 and word not in _STOP}


def _reach(lead: Lead) -> tuple[int, str]:
    kinds = {email.kind or email_kind(email.value) for email in lead.emails}
    if kinds - {"generic"}:
        return 15, "has a direct email address"
    if kinds:
        return 7, "only a shared inbox (info@ and the like)"
    if lead.phones:
        return 3, "phone only, no email"
    return 0, "no way to contact it"


def heuristic_score(lead: Lead, icp: str, offer: str | None = None) -> HeuristicScore:
    """Category and site words against the ICP's words, plus how reachable the lead is.

    A lead whose category matches the offer but not the ICP is likely a competitor and is capped low.
    """
    wanted = _stems(icp)
    category = _stems(lead.category)
    score, reasons = 30, []

    category_fits = bool(category & wanted)
    if category_fits:
        score += 25
        reasons.append(f"category {lead.category} matches the ideal customer")
    site_terms = _stems(lead.site_text) & wanted
    if site_terms:
        score += min(len(site_terms) * _SITE_TERM_POINTS, _SITE_TERM_CAP)
        reasons.append(f"site mentions {len(site_terms)} of the ideal customer's terms")
    if lead.website:
        score += 10 if lead.crawl_status == "ok" else 5
    else:
        reasons.append("no website")
    points, reach = _reach(lead)
    score += points + (5 if lead.phones and points != 3 else 0)
    reasons.append(reach)

    if offer and (category & _stems(offer)) and not category_fits:
        score = min(score, 15)
        reasons.insert(0, "its category matches what you sell: likely a competitor")
    if points == 0:
        score = min(score, 20)
    return HeuristicScore(score=max(0, min(100, score)), reasons=reasons[:4])
