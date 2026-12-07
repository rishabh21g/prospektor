"""Lead rows and their children as the API's `Lead`. Suppression is applied afterwards (`lead_listing.shape`)."""

from collections.abc import Iterable, Sequence
from typing import Any

from sqlalchemy import Row

from prospektor.interfaces.api_v2.schemas.leads import Contact, Lead, LeadSource

_COPIED = (
    "id", "search_id", "place_key", "name", "category", "address", "locality", "postcode", "region", "country",
    "lat", "lng", "website", "domain", "confidence", "crawl_status", "icp_score", "icp_reasons", "icp_signals",
    "outreach_angle", "outreach_opener", "created_at",
)  # fmt: skip


def contact_of(row: Row) -> Contact:
    return Contact(
        value=row.value,
        source=row.source,
        page=row.page_url,
        confirmed=row.confirmed_on_site,
        kind=row.email_kind,
        mx=row.mx,
        verification=row.verification,
        verified_at=row.verified_at,
        fetched_at=row.fetched_at,
        key_owner=row.key_scope,
    )


def data_tags(contacts: Iterable[Row], sources: Iterable[Row]) -> list[str]:
    """The customer-key sources whose terms travel with the lead's values."""
    tags = {row.source for row in (*contacts, *sources) if row.key_scope == "customer"}
    tags |= {row.via_source for row in (*contacts, *sources) if row.via_source}
    return sorted(tags)


def _fields(lead: Row, contacts: Sequence[Row], sources: Sequence[Row], list_ids: Sequence[str]) -> dict[str, Any]:
    by_kind: dict[str, list[Row]] = {"phone": [], "email": [], "social": [], "website": []}
    for row in contacts:
        by_kind.setdefault(row.kind, []).append(row)
    return {name: getattr(lead, name) for name in _COPIED} | {
        "list_ids": list(list_ids),
        # Not filled from `sync_links` yet.
        "pushed_to": [],
        "phones": [contact_of(row) for row in by_kind["phone"]],
        "emails": [contact_of(row) for row in by_kind["email"]],
        "socials": list(dict.fromkeys(row.value for row in by_kind["social"])),
        "sources": [
            LeadSource(source=row.source, source_id=row.source_record_id, fetched_at=row.fetched_at) for row in sources
        ],
        "data_tags": data_tags(contacts, sources),
        "mail": (getattr(lead, "attributes", None) or {}).get("mail"),
    }


def lead_of(lead: Row, contacts: Sequence[Row], sources: Sequence[Row], list_ids: Sequence[str]) -> Lead:
    return Lead(**_fields(lead, contacts, sources, list_ids))
