"""Whether a crawled website is this business's own, before anything read from it is attached."""

from dataclasses import dataclass, field

from rapidfuzz import fuzz

from prospektor.resolution.keys import name_key

NAME_SIMILARITY = 80


@dataclass(frozen=True)
class LeadFacts:
    name: str
    phones: frozenset[str] = frozenset()  # E.164
    postcode: str | None = None
    registry_id: str | None = None


@dataclass(frozen=True)
class SiteFacts:
    """What the crawl saw on the site (`site_cache.structured`)."""

    phones: frozenset[str] = frozenset()  # E.164
    postcodes: frozenset[str] = frozenset()
    names: tuple[str, ...] = field(default=())  # JSON-LD names, page titles, the site name
    registry_ids: frozenset[str] = frozenset()


def _squash(postcode: str) -> str:
    return postcode.replace(" ", "").lower()


def site_agreement(lead: LeadFacts, site: SiteFacts) -> str | None:
    """What ties the site to the lead: `phone`, `postcode`, `name` or `registry_id`. None when nothing does.

    With None the website is kept flagged `unconfirmed`, nothing crawled from it is attached, and
    the next candidate website is tried.
    """
    if lead.phones & site.phones:
        return "phone"
    if lead.postcode and _squash(lead.postcode) in {_squash(postcode) for postcode in site.postcodes}:
        return "postcode"
    key = name_key(lead.name)
    if any(fuzz.token_sort_ratio(key, name_key(name)) >= NAME_SIMILARITY for name in site.names):
        return "name"
    if lead.registry_id and lead.registry_id in site.registry_ids:
        return "registry_id"
    return None
