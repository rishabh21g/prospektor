"""What an `enrich_place` connector is given and what it returns."""

from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel

from prospektor.sources.record import ContactValue

# The order the customer-key step asks them in. A name not listed runs after these.
ENRICH_ORDER = ("apollo", "prospeo")


def named(sources: Iterable[str] | None) -> list[str]:
    """The `enrich_place` sources a search named, in the order they are asked."""
    wanted = set(sources or ())
    return [name for name in ENRICH_ORDER if name in wanted]


class LeadView(BaseModel, frozen=True):
    """One lead as a connector may see it: this org's own values, nothing of another's."""

    name: str
    domain: str
    website: str | None = None
    country: str | None = None  # ISO 3166-1 alpha-2: what a returned phone is validated against
    people: bool = False  # the search keeps personal addresses, so a named person may be looked up


class Enrichment(BaseModel):
    """One provider's answer about one lead. Every value is the org's alone."""

    record_id: str  # the provider's own id of the company: the lead's `lead_sources` row
    phones: list[ContactValue] = []
    emails: list[ContactValue] = []
    # Firmographics and, when asked for, the matched person's name and title: `lead_sources.attributes`.
    attributes: dict[str, Any] = {}
