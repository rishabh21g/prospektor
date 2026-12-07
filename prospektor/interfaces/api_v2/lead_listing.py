"""Lead pages for `GET /leads` and `GET /searches/{id}/leads`: filters, sort, cursor, shaping."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import Query
from pydantic import ValidationError
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.interfaces.api_v2.errors import validation_failed
from prospektor.interfaces.api_v2.pagination import PageParams, binding_of, cut, decode_cursor, encode_cursor, invalid_cursor
from prospektor.interfaces.api_v2.presenters.leads import lead_of
from prospektor.interfaces.api_v2.schemas.leads import Lead, LeadPage
from prospektor.storage import lead_reads, suppression_store
from prospektor.storage.lead_reads import VERIFICATIONS, LeadFilter, LeadSort

SCORED_DEFAULT = "-score"
DEFAULT_SORT = "-confidence"


def _utc(when: datetime | None) -> datetime | None:
    return when.replace(tzinfo=UTC) if when is not None and when.tzinfo is None else when


def lead_filter(
    search_id: str | None = None,
    list_id: str | None = None,
    q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    has_email: bool | None = None,
    has_phone: bool | None = None,
    has_website: bool | None = None,
    verified: bool | None = None,
    verification: str | None = None,
    email_kind: Literal["generic", "personal"] | None = None,
    min_score: Annotated[int | None, Query(ge=0, le=100)] = None,
    max_score: Annotated[int | None, Query(ge=0, le=100)] = None,
    pushed_to: str | None = None,
    category: str | None = None,
    country: str | None = None,
    locality: str | None = None,
    source: str | None = None,
    crawl_status: Literal["ok", "blocked", "robots", "error"] | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
) -> LeadFilter:
    """The query parameters of a lead list as a `LeadFilter`."""
    wanted = LeadFilter(
        search_id=search_id, list_id=list_id, q=q, has_email=has_email, has_phone=has_phone, has_website=has_website,
        verified=verified, verification=verification, email_kind=email_kind, min_score=min_score, max_score=max_score,
        pushed_to=pushed_to, category=category, country=country, locality=locality, source=source,
        crawl_status=crawl_status, created_after=_utc(created_after), created_before=_utc(created_before),
    )  # fmt: skip
    check_filter(wanted)
    return wanted


def check_filter(wanted: LeadFilter) -> None:
    """What the field types cannot say. Raises `422 validation_failed`."""
    unknown = sorted(set(lead_reads.split(wanted.verification or "")) - VERIFICATIONS)
    if unknown:
        raise validation_failed({"verification": f"unknown values {unknown}; known: {sorted(VERIFICATIONS)}"})


def sort_of(text: str | None, search: Row | None) -> LeadSort:
    """The asked sort, or the default: by score when the search had an `icp`, else by confidence."""
    if text is None:
        text = SCORED_DEFAULT if search is not None and search.params.get("icp") else DEFAULT_SORT
    try:
        return LeadSort.parse(text)
    except ValidationError:
        raise validation_failed({"sort": "must be score, confidence, name or created_at, with `-` for descending"}) from None


def _position(sort: LeadSort, cursor: dict[str, Any]) -> tuple[Any, str]:
    """`(sort value, id)` from a decoded cursor, in the types the columns compare with."""
    try:
        value, lead_id = cursor["k"], cursor["id"]
        if sort.key == "created_at":
            value = datetime.fromisoformat(value)
        if not isinstance(lead_id, str) or value is None:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise invalid_cursor() from None
    return value, lead_id


async def shape(session: AsyncSession, org_id: str, rows: Sequence[Row]) -> list[Lead]:
    """Leads with their contacts, sources and lists, less what the suppression lists block: a page may come back short."""
    lead_ids = [row.id for row in rows]
    contacts = await lead_reads.contacts_of(session, org_id, lead_ids)
    sources = await lead_reads.sources_of(session, org_id, lead_ids)
    lists = await lead_reads.list_ids_of(session, org_id, lead_ids)
    shaped = [lead_of(row, contacts.get(row.id, []), sources.get(row.id, []), lists.get(row.id, [])) for row in rows]
    # THE SUPPRESSION SEAM: every lead any route returns or exports passes through here.
    return await suppression_store.visible_leads(session, org_id, shaped)


async def lead_page(
    session: AsyncSession,
    org_id: str,
    secret: bytes,
    wanted: LeadFilter,
    sort: LeadSort,
    params: PageParams,
    *,
    search: Row | None = None,
    complete: bool | None = None,
) -> LeadPage:
    """One page. `search` is the row `wanted.search_id` names: its id range prunes the query to one partition."""
    binding = binding_of(list="leads", filter=wanted.model_dump(mode="json"), sort=str(sort))
    after = _position(sort, decode_cursor(secret, params.cursor, binding)) if params.cursor else None
    id_range = lead_reads.search_id_range(search.created_at) if search is not None else None
    rows, more = cut(
        await lead_reads.page(session, org_id, wanted, sort, limit=params.limit + 1, after=after, id_range=id_range),
        params.limit,
    )
    next_cursor = encode_cursor(secret, {"k": rows[-1].sort_key, "id": rows[-1].id}, binding) if more else None
    total = await lead_reads.count(session, org_id, wanted, id_range) if params.include_total else None
    return LeadPage(
        data=await shape(session, org_id, rows), next_cursor=next_cursor, total=total, complete=complete
    )
