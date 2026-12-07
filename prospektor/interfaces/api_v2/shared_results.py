"""The public page of a share link: which leads, and how little of each.

Left out before anything is shaped: what a customer-key source supplied, and personal-looking
emails. Then the suppression seam, as for every lead that leaves. Then the public fields only.
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db.engine import set_org
from prospektor.interfaces.api_v2.lead_listing import sort_of
from prospektor.interfaces.api_v2.pagination import binding_of, cut, decode_cursor, encode_cursor, invalid_cursor
from prospektor.interfaces.api_v2.presenters.leads import lead_of
from prospektor.interfaces.api_v2.schemas.leads import Lead
from prospektor.interfaces.api_v2.schemas.share_links import SharedBusiness, SharedResults
from prospektor.storage import lead_reads, lists, search_reads, suppression_store
from prospektor.storage.lead_reads import LeadFilter, LeadSort
from prospektor.storage.leads import key_scope

_CUSTOMER = "customer"
_BY_NAME = LeadSort(key="name")
_PUBLIC_FIELDS = ("name", "category", "address", "locality", "postcode", "region", "country", "lat", "lng", "website")


def reshareable(contact: Row) -> bool:
    """Not obtained with the org's own key, directly or through a value such a source supplied."""
    return contact.key_scope != _CUSTOMER and contact.via_source is None


def _own_website(lead: Row, contacts: Sequence[Row]) -> bool:
    """False when the website is known only from a customer-key source."""
    suppliers = [contact for contact in contacts if contact.kind == "website" and contact.value == lead.website]
    return not suppliers or any(reshareable(contact) for contact in suppliers)


def public_lead(lead: Row, contacts: Sequence[Row]) -> Lead | None:
    """The lead with only what may be reshared; None when its core fields came from a customer-key source."""
    if key_scope(lead.core_source) == _CUSTOMER:
        return None
    kept = [c for c in contacts if reshareable(c) and not (c.kind == "email" and c.email_kind == "personal")]
    shaped = lead_of(lead, kept, [], [])
    return shaped if _own_website(lead, contacts) else shaped.model_copy(update={"website": None, "domain": None})


def _values(contacts: Sequence[Any]) -> list[str]:
    return list(dict.fromkeys(contact.value for contact in contacts))


def business_of(lead: Lead) -> SharedBusiness:
    return SharedBusiness(
        **{name: getattr(lead, name) for name in _PUBLIC_FIELDS}, phones=_values(lead.phones), emails=_values(lead.emails)
    )


def _position(cursor: dict[str, Any]) -> tuple[Any, str]:
    value, lead_id = cursor.get("k"), cursor.get("id")
    if value is None or not isinstance(lead_id, str):
        raise invalid_cursor()
    return value, lead_id


async def page(session: AsyncSession, secret: bytes, link: Row, *, cursor: str | None, limit: int) -> SharedResults | None:
    """One page of what the link shows now. None when its search or list is no longer there to read."""
    org_id = link.org_id
    # The org comes from the link alone, whoever is asking.
    await set_org(session, org_id)
    if link.search_id:
        search = await search_reads.get(session, org_id, link.search_id)
        if search is None:
            return None
        wanted, sort = LeadFilter(search_id=search.id), sort_of(None, search)
        id_range = lead_reads.search_id_range(search.created_at)
    elif await lists.get(session, org_id, link.list_id) is None:
        return None
    else:
        wanted, sort, id_range = LeadFilter(list_id=link.list_id), _BY_NAME, None
    binding = binding_of(share=link.id, sort=str(sort))
    after = _position(decode_cursor(secret, cursor, binding)) if cursor else None
    rows, more = cut(
        await lead_reads.page(session, org_id, wanted, sort, limit=limit + 1, after=after, id_range=id_range), limit
    )
    contacts = await lead_reads.contacts_of(session, org_id, [row.id for row in rows])
    shaped = [lead for row in rows if (lead := public_lead(row, contacts.get(row.id, []))) is not None]
    # The suppression seam (compliance C5): as the lists stand at this read.
    visible = await suppression_store.visible_leads(session, org_id, shaped)
    return SharedResults(
        title=link.title,
        kind="search" if link.search_id else "list",
        expires_at=link.expires_at,
        data=[business_of(lead) for lead in visible],
        next_cursor=encode_cursor(secret, {"k": rows[-1].sort_key, "id": rows[-1].id}, binding) if more else None,
    )
