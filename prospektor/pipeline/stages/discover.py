"""discover: one page of a live source, fetched with the org's own key.

A page costs the org money, so each is its own task: the page is stored with the connector's resume
token before the next is asked for, and a restart continues from the last stored one.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
from pydantic import BaseModel

from prospektor.pipeline.models import Plan, Search
from prospektor.sources.base import CallContext, PlaceQuery
from prospektor.sources.budget import Budget
from prospektor.sources.enablement import REASONS, OrgSourceState, month_room, search_cap
from prospektor.sources.errors import SourceBudgetExceeded, SourceError, SourceRejected
from prospektor.sources.record import PlaceRecord

# One page's own bound; the search as a whole is bounded by the scheduler's reaper.
PAGE_DEADLINE = timedelta(minutes=10)


class Page(BaseModel):
    """What a `discover:<source>:<n>` task stores in its row."""

    source: str
    connection_id: str
    records: list[PlaceRecord] = []
    resume_token: str | None = None  # None: the source has nothing more for this search
    calls: int = 0  # requests this search has made to the source so far, this page included
    usd: Decimal = Decimal(0)
    stopped: str | None = None  # why the source ended early, as the user reads it
    rejected: bool = False  # the key was refused: the connection needs attention
    warnings: list[str] = []


def query_of(search: Search, plan: Plan) -> PlaceQuery:
    area = plan.region
    circle = area.radius_km is not None
    return PlaceQuery(
        bbox=area.bbox,
        center=(area.lat, area.lng) if circle else None,
        radius_km=area.radius_km,
        category_ids=plan.categories,
        limit=search.limit,
    )


async def discover(
    search: Search,
    plan: Plan,
    connector: Any,
    *,
    org_id: str,
    state: OrgSourceState,
    credential: str,
    previous: Page | None,
    http: httpx.AsyncClient,
    month_calls: int = 0,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Page:
    """The page after `previous`. A failure worth another attempt is raised; every other ending is a Page.

    `month_calls` is what the org's key was asked this month before this page, this search's pages included.
    """
    source = connector.spec.name
    max_calls, max_usd = search_cap(state, (search.source_budgets or {}).get(source))
    spent = previous.calls if previous else 0
    # The month's room is in requests from now on; the budget counts the search's from its first page.
    room = month_room(state, month_calls)
    monthly = room is not None and (max_calls is None or spent + room < max_calls)
    if monthly:
        max_calls = spent + room
    budget = Budget(source, max_calls, max_usd, calls=spent, usd=previous.usd if previous else Decimal(0))
    page = Page(source=source, connection_id=state.connection_id or "")
    call = CallContext(
        org_id=org_id,
        search_id=search.id,
        budget=budget,
        deadline=now() + PAGE_DEADLINE,
        http=http,
        credential=credential,
        emit=page.warnings.append,
    )
    pages = connector.search(query_of(search, plan), call, previous.resume_token if previous else None)
    try:
        found = await anext(pages, None)
    except SourceRejected as refused:
        page.stopped, page.rejected = str(refused), True
    except SourceBudgetExceeded:
        if monthly and max_calls is not None and budget.calls >= max_calls:
            page.stopped = REASONS["month_cap"]
        else:
            page.stopped = f"the cap on its requests was reached after {budget.calls} requests (${budget.usd})"
    except SourceError as failed:
        if failed.retry:
            raise
        page.stopped = str(failed)
    else:
        if found is not None:
            page.records, page.resume_token = found.records, found.resume_token
    finally:
        await pages.aclose()
    page.calls, page.usd = budget.calls, budget.usd
    return page
