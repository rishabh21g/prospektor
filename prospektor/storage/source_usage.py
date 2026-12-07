"""What an org's own key has been asked this calendar month (UTC), from `usage_counters`.

The worker adds each page's requests in the page's own transaction; the monthly cap is read from the sum.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.credits import usage
from prospektor.db import models

COUNTERS = models.UsageCounter.__table__
METRIC = "provider_calls"
KEY_OWNER = "customer"


def month_start(today: date | None = None) -> date:
    return (today or datetime.now(UTC).date()).replace(day=1)


async def month_calls(session: AsyncSession, org_id: str, source: str, today: date | None = None) -> int:
    """Requests made with the org's key to this source since the first of the month."""
    found = await session.execute(
        select(func.coalesce(func.sum(COUNTERS.c.value), 0)).where(
            COUNTERS.c.org_id == org_id, COUNTERS.c.metric == METRIC, COUNTERS.c.source == source,
            COUNTERS.c.key_owner == KEY_OWNER, COUNTERS.c.day >= month_start(today),
        )  # fmt: skip
    )
    return int(found.scalar_one())


async def record_calls(session: AsyncSession, org_id: str, source: str, calls: int, usd: Decimal) -> None:
    await usage.record(
        session, org_id, {METRIC: calls}, source=source, key_owner=KEY_OWNER, est_cost_usd=usd
    )
