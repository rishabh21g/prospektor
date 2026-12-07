"""What the API reads about searches. Every query names the org, beside row-level security.

The functions take the request's session and never commit. Counters of an open search are counted
from `search_tasks` and the lead flags, so they are exact and need no Redis.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Row, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.db import models
from prospektor.db.partitions import month_of, partition_name

SEARCHES = models.Search.__table__
EVENTS = models.SearchEvent.__table__
TASKS = models.SearchTask.__table__
LEADS = models.Lead.__table__
ORGS = models.Org.__table__
USERS = models.User.__table__
LISTS = models.LeadList.__table__
COUNTERS = models.UsageCounter.__table__

ACTIVE = ("queued", "running", "cancelling")
TASK_OPEN = ("pending", "queued", "running")


class SearchFilter(BaseModel, frozen=True):
    statuses: tuple[str, ...] = ()
    created_by: str | None = None
    q: str | None = None


class LeadCounts(BaseModel, frozen=True):
    leads: int = 0
    with_website: int = 0
    with_email: int = 0
    with_phone: int = 0


class StageCount(BaseModel):
    """Tasks of one stage kind in one search: all of them, and those not finished."""

    total: int = 0
    open: int = 0

    @property
    def done(self) -> int:
        return self.total - self.open


class Live(BaseModel):
    """What only an open search needs counted; `message` is the latest stored event's sentence."""

    message: str | None = None
    crawl_cached: int | None = None
    stages: dict[str, StageCount] = {}
    leads: LeadCounts | None = None


def like(text: str) -> str:
    """`text` as an ILIKE "contains" pattern, with its own wildcards made literal."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _conditions(org_id: str, wanted: SearchFilter) -> list[Any]:
    found = [SEARCHES.c.org_id == org_id]
    if wanted.statuses:
        found.append(SEARCHES.c.status.in_(wanted.statuses))
    if wanted.created_by:
        actor = wanted.created_by
        found.append(or_(SEARCHES.c.created_by_user_id == actor, SEARCHES.c.api_key_id == actor))
    if wanted.q:
        pattern = like(wanted.q)
        columns = (SEARCHES.c.params["name"].astext, SEARCHES.c.category_query, SEARCHES.c.region_query, SEARCHES.c.region_name)
        found.append(or_(*(column.ilike(pattern, escape="\\") for column in columns)))
    return found


async def get(session: AsyncSession, org_id: str, search_id: str) -> Row | None:
    """None for another org's search, exactly as for one that does not exist."""
    found = await session.execute(select(SEARCHES).where(SEARCHES.c.id == search_id, SEARCHES.c.org_id == org_id))
    return found.one_or_none()


async def page(
    session: AsyncSession, org_id: str, wanted: SearchFilter, *, before: tuple[datetime, str] | None, limit: int
) -> list[Row]:
    """Newest first, the id as tie-breaker; `before` is the last row of the previous page."""
    query = select(SEARCHES).where(*_conditions(org_id, wanted))
    if before is not None:
        created_at, search_id = before
        query = query.where(
            or_(SEARCHES.c.created_at < created_at, and_(SEARCHES.c.created_at == created_at, SEARCHES.c.id < search_id))
        )
    query = query.order_by(SEARCHES.c.created_at.desc(), SEARCHES.c.id.desc()).limit(limit)
    return list((await session.execute(query)).all())


async def count(session: AsyncSession, org_id: str, wanted: SearchFilter) -> int:
    query = select(func.count()).select_from(SEARCHES).where(*_conditions(org_id, wanted))
    return (await session.execute(query)).scalar_one()


async def _messages(session: AsyncSession, org_id: str, search_ids: Sequence[str]) -> dict[str, str]:
    """`searches.event_seq` is the last sequence number issued, so that row is the latest event."""
    query = (
        select(EVENTS.c.search_id, EVENTS.c.message)
        .join(SEARCHES, and_(SEARCHES.c.id == EVENTS.c.search_id, SEARCHES.c.event_seq == EVENTS.c.seq))
        .where(EVENTS.c.org_id == org_id, EVENTS.c.search_id.in_(search_ids))
    )
    return {row.search_id: row.message for row in await session.execute(query)}


async def _crawl_cached(session: AsyncSession, org_id: str, search_ids: Sequence[str]) -> dict[str, int]:
    query = select(EVENTS.c.search_id, EVENTS.c.data["cached"].as_integer()).where(
        EVENTS.c.org_id == org_id,
        EVENTS.c.search_id.in_(search_ids),
        EVENTS.c.type == "stage.started",
        EVENTS.c.stage == "crawl",
    )
    return {search_id: cached for search_id, cached in await session.execute(query) if cached is not None}


async def _stages(session: AsyncSession, org_id: str, search_ids: Sequence[str]) -> dict[str, dict[str, StageCount]]:
    kind = func.split_part(TASKS.c.stage, ":", 1)
    query = (
        select(TASKS.c.search_id, kind, func.count(), func.count().filter(TASKS.c.state.in_(TASK_OPEN)))
        .where(TASKS.c.org_id == org_id, TASKS.c.search_id.in_(search_ids))
        .group_by(TASKS.c.search_id, kind)
    )
    found: dict[str, dict[str, StageCount]] = {}
    for search_id, name, total, still_open in await session.execute(query):
        found.setdefault(search_id, {})[name] = StageCount(total=total, open=still_open)
    return found


async def _lead_counts(session: AsyncSession, org_id: str, created: Mapping[str, datetime]) -> dict[str, LeadCounts]:
    """One grouped count, pruned to the months the searches' leads live in."""
    lows = [ids.time_prefix("lead", created_at) for created_at in created.values()]
    query = (
        select(
            LEADS.c.search_id,
            func.count(),
            func.count().filter(LEADS.c.has_website),
            func.count().filter(LEADS.c.has_email),
            func.count().filter(LEADS.c.has_phone),
        )
        .where(
            LEADS.c.org_id == org_id,
            LEADS.c.search_id.in_(list(created)),
            LEADS.c.id >= min(lows),
            LEADS.c.id < max(lows) + "~",
        )
        .group_by(LEADS.c.search_id)
    )
    return {
        search_id: LeadCounts(leads=leads, with_website=sites, with_email=emails, with_phone=phones)
        for search_id, leads, sites, emails, phones in await session.execute(query)
    }


async def live(session: AsyncSession, org_id: str, rows: Sequence[Row]) -> dict[str, Live]:
    """The latest message of every search, and the counters of those still open, in four queries."""
    if not rows:
        return {}
    everyone = [row.id for row in rows]
    still_open = {row.id: row.created_at for row in rows if row.status in ACTIVE and row.status != "queued"}
    messages = await _messages(session, org_id, everyone)
    found = {search_id: Live(message=messages.get(search_id)) for search_id in everyone}
    if not still_open:
        return found
    cached = await _crawl_cached(session, org_id, list(still_open))
    stages = await _stages(session, org_id, list(still_open))
    counted = await _lead_counts(session, org_id, still_open)
    for search_id in still_open:
        found[search_id].crawl_cached = cached.get(search_id)
        found[search_id].stages = stages.get(search_id, {})
        found[search_id].leads = counted.get(search_id, LeadCounts())
    return found


async def active_counts(session: AsyncSession, org_id: str) -> dict[str, int]:
    """How many of the org's searches are in each active status."""
    query = (
        select(SEARCHES.c.status, func.count())
        .where(SEARCHES.c.org_id == org_id, SEARCHES.c.status.in_(ACTIVE))
        .group_by(SEARCHES.c.status)
    )
    return {status: number for status, number in await session.execute(query)}


async def submitted_today(session: AsyncSession, org_id: str) -> int:
    today = datetime.now(UTC).date()
    query = select(func.coalesce(func.sum(COUNTERS.c.value), 0)).where(
        COUNTERS.c.org_id == org_id, COUNTERS.c.day == today, COUNTERS.c.metric == "searches"
    )
    return (await session.execute(query)).scalar_one()


async def org_settings(session: AsyncSession, org_id: str) -> dict[str, Any]:
    found = await session.execute(select(ORGS.c.settings).where(ORGS.c.id == org_id))
    return found.scalar_one_or_none() or {}


async def email_verified(session: AsyncSession, user_id: str) -> bool:
    found = await session.execute(select(USERS.c.email_verified_at).where(USERS.c.id == user_id))
    return found.scalar_one_or_none() is not None


async def list_exists(session: AsyncSession, org_id: str, list_id: str) -> bool:
    found = await session.execute(
        select(LISTS.c.id).where(LISTS.c.id == list_id, LISTS.c.org_id == org_id, LISTS.c.archived_at.is_(None))
    )
    return found.first() is not None


async def lead_partition_ready(session: AsyncSession, now: datetime | None = None) -> bool:
    """Whether this month's `leads` partition exists. The scheduler and `db upgrade` create it ahead of time."""
    name = partition_name("leads", month_of(now or datetime.now(UTC)))
    return (await session.execute(select(func.to_regclass(name)))).scalar_one() is not None
