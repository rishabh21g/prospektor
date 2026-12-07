"""The pages a live source returned for a search, kept on their `discover:<source>:<n>` task rows.

`search_tasks` is the org's own table, so customer-key records wait here and nowhere shared.
`resolve` reads them and clears them in the transaction that stores the leads.
"""

from typing import Any

from sqlalchemy import Row, null, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db import models
from prospektor.sources.record import PlaceRecord

TASKS = models.SearchTask.__table__
_PREFIX = "discover:"
_FORGET_TOKEN = text("""
UPDATE search_tasks SET result = result - 'resume_token'
 WHERE org_id = :org_id AND search_id = :search_id AND lead_id = '' AND stage = :stage AND result IS NOT NULL
""")


def stage_of(source: str, page: int) -> str:
    return f"{_PREFIX}{source}:{page}"


def source_and_page(stage: str) -> tuple[str, int]:
    _, source, page = stage.split(":")
    return source, int(page)


def _pages(org_id: str, search_id: str) -> tuple:
    return TASKS.c.org_id == org_id, TASKS.c.search_id == search_id, TASKS.c.lead_id == "", TASKS.c.stage.like(f"{_PREFIX}%")


async def page(session: AsyncSession, org_id: str, search_id: str, source: str, number: int) -> dict[str, Any] | None:
    """What the page's task stored: its records, the resume token and the spend so far. None: not stored."""
    found = await session.execute(
        select(TASKS.c.result).where(
            TASKS.c.org_id == org_id, TASKS.c.search_id == search_id, TASKS.c.lead_id == "",
            TASKS.c.stage == stage_of(source, number), TASKS.c.state == "succeeded",
        )  # fmt: skip
    )
    return found.scalar_one_or_none()


async def forget_token(session: AsyncSession, org_id: str, search_id: str, source: str, number: int) -> None:
    """A token is needed only until the next page is stored; it is the bulk of a page's row."""
    scope = {"org_id": org_id, "search_id": search_id, "stage": stage_of(source, number)}
    await session.execute(_FORGET_TOKEN, scope)


async def stored(session: AsyncSession, org_id: str, search_id: str) -> list[Row]:
    """Every page of the search, in page order within each source."""
    found = await session.execute(
        select(TASKS.c.stage, TASKS.c.state, TASKS.c.result, TASKS.c.error_message)
        .where(*_pages(org_id, search_id))
        .order_by(TASKS.c.created_at, TASKS.c.stage)
    )
    return list(found.all())


def records_of(pages: list[Row]) -> list[PlaceRecord]:
    return [
        PlaceRecord.model_validate(record)
        for row in pages
        if row.state == "succeeded" and row.result
        for record in row.result.get("records") or []
    ]


def connections_of(pages: list[Row]) -> dict[str, str]:
    """source -> the connection whose key fetched its pages: what its values are stored under."""
    return {
        source_and_page(row.stage)[0]: row.result["connection_id"]
        for row in pages
        if row.result and row.result.get("connection_id")
    }


def failed_sources(pages: list[Row]) -> list[str]:
    """Sources whose last page failed for good: the search went on without the rest of them."""
    return sorted({source_and_page(row.stage)[0] for row in pages if row.state == "failed"})


async def clear(session: AsyncSession, org_id: str, search_id: str) -> None:
    """Drop the staged records and tokens once the leads hold them."""
    await session.execute(TASKS.update().where(*_pages(org_id, search_id)).values(result=null()))
