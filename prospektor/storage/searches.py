"""The `searches` row as the stages need it: the request, the plan, the stage and the tally.

`queued → running` belongs to the task protocol (`task_store.start_search`). The two functions that
end a search settle its credits first, in the same transaction, so no caller can end one unsettled.

Where the tally lives: nowhere of its own. Each handler stores its stage's outcome in the task
row it completes (`task_result`), and `tally` folds those rows; crawl statuses are counted per
site from `leads`. So a retried task is counted once and `finalize` recomputes from Postgres.
"""

from typing import Any

from pydantic import BaseModel
from sqlalchemy import Row, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import credits, ids
from prospektor.core.models import BBox, Region
from prospektor.db import models
from prospektor.pipeline.models import (
    AiOutcome,
    EnrichOutcome,
    MergeOutcome,
    Plan,
    ResolveOutcome,
    Search,
    Tally,
)
from prospektor.storage.lane import Lane

SEARCHES = models.Search.__table__
TASKS = models.SearchTask.__table__
LEADS = models.Lead.__table__

STAGES = ("queued", "planning", "discovering", "processing", "finalizing", "done")
OPEN = ("running", "cancelling")
TERMINAL = ("done", "partial", "failed", "cancelled")


def search_params(search: Search) -> dict[str, Any]:
    """A Search as `searches.params` keeps it: the request, without the id."""
    return search.model_dump(mode="json", exclude={"id"})


def search_of(row: Row) -> Search:
    """Field names are the API's `SearchParams`; what a stage has no use for is left behind."""
    known = {name: value for name, value in row.params.items() if name in Search.model_fields}
    asked = {"category": row.category_query, "region": row.region_query, "limit": row.lead_limit}
    return Search.model_validate(known | asked | {"id": row.id})


def task_result(outcome: BaseModel) -> dict[str, Any]:
    """What a handler stores in `search_tasks.result` for `tally` to fold. Lead ids are left out: small rows."""
    return outcome.model_dump(mode="json", exclude={"lead_ids"})


async def load_search(session: AsyncSession, search_id: str) -> Search:
    """Raises LookupError. The caller has scoped the transaction to the org (`set_org`)."""
    row = (await session.execute(select(SEARCHES).where(SEARCHES.c.id == search_id))).one_or_none()
    if row is None:
        raise LookupError(f"No search {search_id}.")
    return search_of(row)


def _fold(tally: Tally, stage: str, result: dict[str, Any]) -> None:
    match stage.partition(":")[0]:
        case "resolve":
            tally.resolved(ResolveOutcome.model_validate({"lead_ids": []} | result))
        case "merge":
            tally.merged(MergeOutcome.model_validate(result))
        case "enrich":
            tally.enriched(EnrichOutcome.model_validate(result))
        case "score":
            tally.scored_lead(AiOutcome.model_validate(result))
        case "opener":
            tally.drafted(AiOutcome.model_validate(result))


class SearchRepo:
    def __init__(self, db: AsyncSession | Lane, org_id: str | None = None):
        self._db = Lane.of(db, org_id)
        if self._db.org_id is None:
            raise ValueError("Searches are tenant rows: an org id is required.")
        self._org_id = self._db.org_id

    def _mine(self, search_id: str) -> tuple:
        return SEARCHES.c.id == search_id, SEARCHES.c.org_id == self._org_id

    async def _row(self, search_id: str) -> Row:
        row = (await self._db.execute(select(SEARCHES).where(*self._mine(search_id)))).one_or_none()
        if row is None:
            raise LookupError(f"No search {search_id} in this org.")
        return row

    async def load(self, search_id: str) -> Search:
        return search_of(await self._row(search_id))

    async def _change(self, search_id: str, *conditions: Any, **values: Any) -> bool:
        changed = await self._db.execute(
            SEARCHES.update().where(*self._mine(search_id), *conditions).values(**values).returning(SEARCHES.c.id)
        )
        return changed.first() is not None

    async def enter(self, search_id: str, stage: str) -> bool:
        """Move a running search forward to `stage`. False when it is already past it or has ended,
        so a late or repeated task never moves the stage back."""
        not_past = STAGES[: STAGES.index(stage) + 1]
        return await self._change(
            search_id, SEARCHES.c.status.in_(OPEN), SEARCHES.c.stage.in_(not_past), stage=stage
        )

    async def save_plan(self, search_id: str, plan: Plan) -> None:
        region, bbox = plan.region, plan.region.bbox
        await self._change(
            search_id,
            region_name=region.name,
            center_lat=region.lat,
            center_lng=region.lng,
            radius_km=region.radius_km,
            bbox_west=bbox.west,
            bbox_south=bbox.south,
            bbox_east=bbox.east,
            bbox_north=bbox.north,
            categories=plan.categories,
            snapshot_releases=plan.releases,
        )

    async def load_plan(self, search_id: str) -> Plan | None:
        """None until the plan stage has stored one."""
        row = await self._row(search_id)
        if row.snapshot_releases is None:
            return None
        bbox = BBox(west=row.bbox_west, south=row.bbox_south, east=row.bbox_east, north=row.bbox_north)
        region = Region(
            name=row.region_name, lat=row.center_lat, lng=row.center_lng, bbox=bbox, radius_km=row.radius_km
        )
        return Plan(region=region, categories=row.categories, releases=row.snapshot_releases)

    async def record_resolved(self, search_id: str, *, found: int, leads: int) -> None:
        """The counters `resolve` writes at its stage boundary."""
        await self._change(search_id, found_count=found, lead_count=leads)

    async def tally(self, search_id: str) -> Tally:
        tally = Tally()
        finished = await self._db.execute(
            select(TASKS.c.stage, TASKS.c.result)
            .where(TASKS.c.search_id == search_id, TASKS.c.org_id == self._org_id, TASKS.c.result.is_not(None))
            .order_by(TASKS.c.lead_id, TASKS.c.stage)
        )
        for task in finished:
            if isinstance(task.result, dict):
                _fold(tally, task.stage, task.result)
        tally.crawl_statuses = await self._crawl_statuses(search_id)
        return tally

    async def _crawl_statuses(self, search_id: str) -> dict[str, int]:
        """Per site, not per lead: two branches on one site count once."""
        low = ids.time_prefix("lead", (await self._row(search_id)).created_at)
        counted = await self._db.execute(
            select(LEADS.c.crawl_status, func.count(LEADS.c.website.distinct()))
            .where(
                LEADS.c.search_id == search_id,
                LEADS.c.org_id == self._org_id,
                LEADS.c.id >= low,
                LEADS.c.id < low + "~",
                LEADS.c.crawl_status.is_not(None),
            )
            .group_by(LEADS.c.crawl_status)
        )
        return {status: count for status, count in counted}

    def _enrich_tasks(self, search_id: str) -> tuple:
        return TASKS.c.search_id == search_id, TASKS.c.org_id == self._org_id, TASKS.c.stage == "enrich"

    async def budget_skips(self, search_id: str, counter: str = "verify_skipped_budget") -> int:
        """What a paid step left undone because the credit pool was used up: addresses
        left unverified, or with `find_skipped_budget` the leads the finder was not asked about."""
        skipped = func.sum(TASKS.c.result[counter].as_integer())
        found = await self._db.execute(select(func.coalesce(skipped, 0)).where(*self._enrich_tasks(search_id)))
        return found.scalar_one()

    async def found_emails(self, search_id: str) -> int:
        """Addresses the finder attached, counted from the `enrich` results that settlement charges from."""
        attached = func.sum(func.jsonb_array_length(TASKS.c.result["found_emails"]))
        found = await self._db.execute(
            select(func.coalesce(attached, 0)).where(
                *self._enrich_tasks(search_id), func.jsonb_typeof(TASKS.c.result["found_emails"]) == "array"
            )
        )
        return found.scalar_one()

    async def unavailable(self, search_id: str) -> list[str]:
        """The paid steps a task of this search skipped because the platform's provider was not
        available (`scoring_unavailable`, `verifier_unavailable`), in a stable order."""
        code = TASKS.c.result["unavailable"].as_string()
        found = await self._db.execute(
            select(code)
            .where(TASKS.c.search_id == search_id, TASKS.c.org_id == self._org_id, code.is_not(None))
            .distinct()
        )
        return sorted(found.scalars())

    async def finish(
        self, search_id: str, status: str, summary: dict[str, Any], *, leads: int, error_code: str | None = None
    ) -> bool:
        """The terminal status `finalize` sets. False when the search has already ended: a second run is a no-op.

        `error_code` says why a search that kept its leads is `partial`."""
        if status not in TERMINAL:
            raise ValueError(f"{status!r} is not a terminal status")
        await credits.settle_search(self._db, search_id)
        why = {"error_code": error_code} if error_code else {}
        return await self._change(
            search_id,
            SEARCHES.c.status.in_(OPEN),
            status=status,
            stage="done",
            summary=summary,
            lead_count=leads,
            finished_at=func.now(),
            **why,
        )

    async def fail(self, search_id: str, error_code: str, message: str) -> bool:
        """`plan` or `resolve` raised an error that ends the search; the message is what the user sees."""
        await credits.settle_search(self._db, search_id)
        return await self._change(
            search_id,
            SEARCHES.c.status.in_(("queued", *OPEN)),
            status="failed",
            stage="done",
            error_code=error_code,
            error_message=message,
            finished_at=func.now(),
        )
