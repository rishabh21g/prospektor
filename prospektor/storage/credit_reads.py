"""What the API reads about credits and usage. Every query names the org."""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Row, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db import models

LEDGER = models.CreditLedgerEntry.__table__
COUNTERS = models.UsageCounter.__table__

GROUPS = ("day", "month", "source", "key_owner", "api_key_id")


class LedgerFilter(BaseModel, frozen=True):
    kind: str | None = None
    search_id: str | None = None
    actor_id: str | None = None
    since: datetime | None = None
    until: datetime | None = None


async def ledger_page(
    session: AsyncSession, org_id: str, wanted: LedgerFilter, *, before: int | None, limit: int
) -> list[Row]:
    """Newest first. The id is issued in insert order, so it is the whole sort key (`credit_ledger_org`)."""
    query = select(LEDGER).where(LEDGER.c.org_id == org_id)
    if wanted.kind:
        query = query.where(LEDGER.c.kind == wanted.kind)
    if wanted.search_id:
        # A search's rows carry it as `search_id`; a charge outside a search may name one as its reference.
        query = query.where(or_(LEDGER.c.search_id == wanted.search_id, LEDGER.c.ref_id == wanted.search_id))
    if wanted.actor_id:
        query = query.where(LEDGER.c.actor_id == wanted.actor_id)
    if wanted.since:
        query = query.where(LEDGER.c.created_at >= wanted.since)
    if wanted.until:
        query = query.where(LEDGER.c.created_at < wanted.until)
    if before is not None:
        query = query.where(LEDGER.c.id < before)
    return list((await session.execute(query.order_by(LEDGER.c.id.desc()).limit(limit))).all())


def _dimension(name: str) -> Any:
    if name == "month":
        return func.to_char(COUNTERS.c.day, "YYYY-MM").label("month")
    return COUNTERS.c[name]


async def usage(
    session: AsyncSession,
    org_id: str,
    *,
    first: date,
    last: date,
    metrics: Sequence[str] = (),
    group_by: Sequence[str] = (),
) -> list[Row]:
    """Counter sums per metric and per each asked dimension, both days included."""
    dimensions = [_dimension(name) for name in GROUPS if name in group_by]
    query = (
        select(
            COUNTERS.c.metric,
            *dimensions,
            func.sum(COUNTERS.c.value).label("value"),
            func.sum(COUNTERS.c.est_cost_usd).label("est_cost_usd"),
        )
        .where(COUNTERS.c.org_id == org_id, COUNTERS.c.day >= first, COUNTERS.c.day <= last)
        .group_by(COUNTERS.c.metric, *dimensions)
        .order_by(*dimensions, COUNTERS.c.metric)
    )
    if metrics:
        query = query.where(COUNTERS.c.metric.in_(list(metrics)))
    return list((await session.execute(query)).all())
