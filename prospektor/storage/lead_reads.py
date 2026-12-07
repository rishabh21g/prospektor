"""What the API reads about leads: filtered keyset pages, a lead's children, its activity.

Every query names the org, beside row-level security. A page is ordered by `(sort value, id)` and the
next page starts strictly after the last row, so rows inserted or filled in meanwhile neither repeat
nor skip a lead whose sort value did not change. A query for one search is given the search's id
range, which prunes it to one monthly partition.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ColumnElement, Row, cast, exists, false, func, literal, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import NullType

from prospektor.core import ids
from prospektor.db import models
from prospektor.storage.search_reads import like
from prospektor.taxonomy.resolve import UnknownCategory, resolve_categories

LEADS = models.Lead.__table__
CONTACTS = models.LeadContact.__table__
SOURCES = models.LeadSource.__table__
LIST_LEADS = models.ListLead.__table__
LISTS = models.LeadList.__table__
SEARCHES = models.Search.__table__

SortKey = Literal["score", "confidence", "name", "created_at"]
VERIFICATIONS = frozenset({"ok", "catch_all", "unverified"})
_ACTIVITY_ROWS = 50


class LeadFilter(BaseModel):
    """The lead list's filters: every field optional, combined with AND."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    search_id: str | None = None
    list_id: str | None = None
    q: str | None = Field(default=None, max_length=200)
    has_email: bool | None = None
    has_phone: bool | None = None
    has_website: bool | None = None
    verified: bool | None = None
    verification: str | None = None
    email_kind: Literal["generic", "personal"] | None = None
    min_score: int | None = Field(default=None, ge=0, le=100)
    max_score: int | None = Field(default=None, ge=0, le=100)
    pushed_to: str | None = None
    category: str | None = None
    country: str | None = None
    locality: str | None = None
    source: str | None = None
    crawl_status: str | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None


class LeadSort(BaseModel, frozen=True):
    key: SortKey
    descending: bool = False

    @classmethod
    def parse(cls, text: str) -> "LeadSort":
        """`score` or `-score`. Raises ValueError for a key that is not one of the four."""
        return cls(key=text.removeprefix("-"), descending=text.startswith("-"))  # type: ignore[arg-type]

    def __str__(self) -> str:
        return f"-{self.key}" if self.descending else self.key


def split(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def filter_categories(text: str) -> list[str]:
    """What a category filter matches: each id as sent, and plain words as a search resolves them.

    A lead's `category_ids` hold its category's whole path, so a broad id finds the narrow leads.
    Words nothing resolves match no lead, as an unknown id does.
    """
    names = split(text)
    resolved = []
    for name in names:
        try:
            resolved += resolve_categories(name)
        except UnknownCategory:
            continue
    return list(dict.fromkeys([*names, *resolved]))


def _sort_value(sort: LeadSort) -> ColumnElement[Any]:
    if sort.key == "score":
        # Unscored leads come last in either direction.
        return func.coalesce(LEADS.c.icp_score, -1 if sort.descending else 101)
    if sort.key == "name":
        return func.lower(LEADS.c.name)
    return LEADS.c[sort.key]


def _has_email(org_id: str, *conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    return exists().where(
        CONTACTS.c.lead_id == LEADS.c.id, CONTACTS.c.org_id == org_id, CONTACTS.c.kind == "email", *conditions
    )


def _verification(org_id: str, text: str) -> ColumnElement[bool]:
    wanted = set(split(text))
    stored = wanted - {"unverified"}
    matches: list[ColumnElement[bool]] = []
    if stored:
        matches.append(CONTACTS.c.verification.in_(stored))
    if "unverified" in wanted:
        matches.append(CONTACTS.c.verification.is_(None))
    return _has_email(org_id, or_(*matches)) if matches else false()


def conditions(org_id: str, wanted: LeadFilter, id_range: tuple[str, str] | None = None) -> list[ColumnElement[bool]]:
    found: list[ColumnElement[bool]] = [LEADS.c.org_id == org_id]
    if id_range:
        found += [LEADS.c.id >= id_range[0], LEADS.c.id < id_range[1]]
    if wanted.search_id:
        found.append(LEADS.c.search_id == wanted.search_id)
    if wanted.list_id:
        in_list = exists().where(
            LIST_LEADS.c.lead_id == LEADS.c.id, LIST_LEADS.c.list_id == wanted.list_id, LIST_LEADS.c.org_id == org_id
        )
        found.append(in_list)
    if wanted.q:
        pattern = like(wanted.q)
        found.append(or_(LEADS.c.name.ilike(pattern, escape="\\"), LEADS.c.domain.ilike(pattern, escape="\\")))
    for flag in ("has_email", "has_phone", "has_website"):
        if getattr(wanted, flag) is not None:
            found.append(LEADS.c[flag] == getattr(wanted, flag))
    if wanted.verified is not None:
        found.append(LEADS.c.has_verified_email == wanted.verified)
    if wanted.verification:
        found.append(_verification(org_id, wanted.verification))
    if wanted.email_kind:
        found.append(_has_email(org_id, CONTACTS.c.email_kind == wanted.email_kind))
    if wanted.min_score is not None:
        found.append(LEADS.c.icp_score >= wanted.min_score)
    if wanted.max_score is not None:
        found.append(LEADS.c.icp_score <= wanted.max_score)
    # `pushed_to` is not yet read from `sync_links`: a filter on any target matches no lead.
    if wanted.pushed_to and wanted.pushed_to != "none":
        found.append(false())
    if wanted.category:
        names = filter_categories(wanted.category)
        found.append(or_(LEADS.c.category.in_(names), LEADS.c.category_ids.overlap(names)))
    if wanted.country:
        found.append(LEADS.c.country == wanted.country.upper())
    if wanted.locality:
        found.append(func.lower(LEADS.c.locality) == wanted.locality.lower())
    if wanted.source:
        from_source = exists().where(
            SOURCES.c.lead_id == LEADS.c.id, SOURCES.c.org_id == org_id, SOURCES.c.source == wanted.source
        )
        found.append(from_source)
    if wanted.crawl_status:
        found.append(LEADS.c.crawl_status == wanted.crawl_status)
    if wanted.created_after:
        found.append(LEADS.c.created_at >= wanted.created_after)
    if wanted.created_before:
        found.append(LEADS.c.created_at < wanted.created_before)
        # A lead's id carries its search's creation time, which is never after the lead's own.
        found.append(LEADS.c.id < ids.time_prefix("lead", wanted.created_before) + "~")
    return found


def search_id_range(created_at: datetime) -> tuple[str, str]:
    """Every lead id of a search created at `created_at`."""
    low = ids.time_prefix("lead", created_at)
    return low, low + "~"


async def page(
    session: AsyncSession,
    org_id: str,
    wanted: LeadFilter,
    sort: LeadSort,
    *,
    limit: int,
    after: tuple[Any, str] | None = None,
    id_range: tuple[str, str] | None = None,
) -> list[Row]:
    """`limit` rows in order, each with its `sort_key`. `after` is `(sort_key, id)` of the last row seen."""
    value = _sort_value(sort)
    query = select(LEADS, value.label("sort_key")).where(*conditions(org_id, wanted, id_range))
    if after is not None:
        # Cast in the statement to the column's own type: a REAL read back as 0.7 must compare as the REAL 0.7,
        # not as a double, or every row with that confidence is at once before and after the cursor.
        # An expression with no declared type (`lower(name)`) is text, which needs no cast.
        key = literal(after[0]) if isinstance(value.type, NullType) else cast(literal(after[0]), value.type)
        position = tuple_(key, literal(after[1], type_=LEADS.c.id.type))
        row = tuple_(value, LEADS.c.id)
        query = query.where(row < position if sort.descending else row > position)
    order = (value.desc(), LEADS.c.id.desc()) if sort.descending else (value.asc(), LEADS.c.id.asc())
    return list((await session.execute(query.order_by(*order).limit(limit))).all())


async def count(
    session: AsyncSession, org_id: str, wanted: LeadFilter, id_range: tuple[str, str] | None = None
) -> int:
    query = select(func.count()).select_from(LEADS).where(*conditions(org_id, wanted, id_range))
    return (await session.execute(query)).scalar_one()


async def get(session: AsyncSession, org_id: str, lead_id: str) -> Row | None:
    """A look-up by id prunes to one partition. None for another org's lead."""
    found = await session.execute(select(LEADS).where(LEADS.c.id == lead_id, LEADS.c.org_id == org_id))
    return found.one_or_none()


async def matching_ids(
    session: AsyncSession,
    org_id: str,
    wanted: LeadFilter | None,
    *,
    only: Sequence[str] | None = None,
    exclude: Sequence[str] = (),
    limit: int,
    id_range: tuple[str, str] | None = None,
) -> list[str]:
    """The ids a selection names: a filter with exclusions, or a list of ids. At most `limit`."""
    query = select(LEADS.c.id).where(*conditions(org_id, wanted or LeadFilter(), id_range))
    if only is not None:
        query = query.where(LEADS.c.id.in_(list(only)))
    if exclude:
        query = query.where(LEADS.c.id.not_in(list(exclude)))
    return list((await session.execute(query.order_by(LEADS.c.id).limit(limit))).scalars())


async def _children(session: AsyncSession, query: Any, key: str) -> dict[str, list[Row]]:
    found: dict[str, list[Row]] = {}
    for row in await session.execute(query):
        found.setdefault(getattr(row, key), []).append(row)
    return found


async def contacts_of(session: AsyncSession, org_id: str, lead_ids: Sequence[str]) -> dict[str, list[Row]]:
    """Every observation of every value, one row per source, in display order."""
    if not lead_ids:
        return {}
    query = (
        select(CONTACTS)
        .where(CONTACTS.c.lead_id.in_(list(lead_ids)), CONTACTS.c.org_id == org_id)
        .order_by(CONTACTS.c.lead_id, CONTACTS.c.kind, CONTACTS.c.rank, CONTACTS.c.value, CONTACTS.c.source)
    )
    return await _children(session, query, "lead_id")


async def sources_of(session: AsyncSession, org_id: str, lead_ids: Sequence[str]) -> dict[str, list[Row]]:
    if not lead_ids:
        return {}
    query = (
        select(SOURCES)
        .where(SOURCES.c.lead_id.in_(list(lead_ids)), SOURCES.c.org_id == org_id)
        .order_by(SOURCES.c.lead_id, SOURCES.c.source, SOURCES.c.source_record_id)
    )
    return await _children(session, query, "lead_id")


async def list_ids_of(session: AsyncSession, org_id: str, lead_ids: Sequence[str]) -> dict[str, list[str]]:
    if not lead_ids:
        return {}
    query = (
        select(LIST_LEADS.c.lead_id, LIST_LEADS.c.list_id)
        .where(LIST_LEADS.c.lead_id.in_(list(lead_ids)), LIST_LEADS.c.org_id == org_id)
        .order_by(LIST_LEADS.c.lead_id, LIST_LEADS.c.list_id)
    )
    found: dict[str, list[str]] = {}
    for lead_id, list_id in await session.execute(query):
        found.setdefault(lead_id, []).append(list_id)
    return found


async def other_searches(session: AsyncSession, org_id: str, lead: Row) -> list[Row]:
    """The org's other searches that found the same business (`leads_org_place`), newest first."""
    query = (
        select(SEARCHES.c.id, SEARCHES.c.params["name"].astext.label("name"), SEARCHES.c.created_at)
        .join(LEADS, LEADS.c.search_id == SEARCHES.c.id)
        .where(
            LEADS.c.org_id == org_id,
            SEARCHES.c.org_id == org_id,
            LEADS.c.place_key == lead.place_key,
            LEADS.c.id != lead.id,
        )
        .distinct()
        .order_by(SEARCHES.c.created_at.desc())
        .limit(_ACTIVITY_ROWS)
    )
    return list((await session.execute(query)).all())


async def lists_of(session: AsyncSession, org_id: str, lead_id: str) -> list[Row]:
    query = (
        select(LISTS.c.id, LISTS.c.name)
        .join(LIST_LEADS, LIST_LEADS.c.list_id == LISTS.c.id)
        .where(LIST_LEADS.c.lead_id == lead_id, LIST_LEADS.c.org_id == org_id, LISTS.c.org_id == org_id)
        .order_by(LISTS.c.name)
    )
    return list((await session.execute(query)).all())
