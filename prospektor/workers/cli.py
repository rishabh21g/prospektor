"""`prospektor-admin search ...`: run a search through the workers before the v2 API exists.

Needs PROSPEKTOR_DATABASE_URL and PROSPEKTOR_REDIS_URL, and the workers running.
"""

import asyncio
from typing import Annotated

import typer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor import tasks
from prospektor.ai.outreach import DEFAULT_TONE
from prospektor.core import credits
from prospektor.db import get_engine, get_session_factory
from prospektor.discovery.geocode import parse_radius
from prospektor.pipeline.models import DEFAULT_MIN_CONFIDENCE, Search
from prospektor.storage.redis import RedisCoordination, get_redis
from prospektor.workers.dispatch import send_keys
from prospektor.workers.submit import announce_cancel, request_cancel, submit_search

search_app = typer.Typer(no_args_is_help=True, help="Searches run by the v2 workers.")

_STATUS = text("""
SELECT s.id, s.org_id, s.status, s.stage, s.lead_count, s.found_count, s.error_code, s.error_message,
       s.created_at, s.started_at, s.finished_at, s.summary
  FROM searches s WHERE s.id = :search_id
""")
_TASKS = text("""
SELECT stage, state, count(*) AS tasks FROM search_tasks
 WHERE search_id = :search_id GROUP BY stage, state ORDER BY stage, state
""")
# An org by its id, its name, or the email address of one of its members.
_ORG = text("""
SELECT o.id FROM orgs o
 WHERE o.deleted_at IS NULL
   AND (o.id = :org OR o.name = :org
        OR o.id IN (SELECT m.org_id FROM memberships m JOIN users u ON u.id = m.user_id WHERE u.email = :org))
""")
_ORG_OF = text("SELECT org_id FROM searches WHERE id = :search_id")


def _fail(message: str) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(1)


async def _org_id(session: AsyncSession, org: str) -> str:
    found = (await session.execute(_ORG, {"org": org})).scalars().all()
    if not found:
        raise _fail(f"No organisation with id, name or member email {org!r} in Postgres.")
    if len(found) > 1:
        raise _fail(f"{len(found)} organisations match {org!r}; use the id: {', '.join(found)}")
    return found[0]


async def _closing(work):
    """Run one command's work, then close the pools this process opened."""
    try:
        return await work
    finally:
        await asyncio.gather(tasks.shutdown(), get_redis().aclose(), get_engine().dispose())


async def _submit(org: str, search: Search) -> str:
    async with get_session_factory()() as session:
        org_id = await _org_id(session, org)
        try:
            # This command connects as the tables' owner, so it may create the month's partitions.
            plan = await submit_search(session, org_id, search, create_partitions=True)
        except credits.InsufficientCredits as refused:
            raise _fail(str(refused)) from None
        await session.commit()
    await send_keys([plan])
    return plan.search_id


async def _status(search_id: str) -> None:
    async with get_session_factory()() as session:
        row = (await session.execute(_STATUS, {"search_id": search_id})).one_or_none()
        if row is None:
            raise _fail(f"No search {search_id!r}.")
        counts = (await session.execute(_TASKS, {"search_id": search_id})).all()
    typer.echo(f"{row.id}  {row.status}  stage {row.stage}  leads {row.lead_count}  found {row.found_count}")
    typer.echo(f"created {row.created_at}  started {row.started_at}  finished {row.finished_at}")
    if row.error_code:
        typer.echo(f"error {row.error_code}: {row.error_message}")
    if row.summary:
        typer.echo(f"summary {row.summary}")
    for task in counts:
        typer.echo(f"  {task.stage:<10} {task.state:<10} {task.tasks}")


async def _cancel(search_id: str, keep_results: bool) -> str | None:
    async with get_session_factory()() as session:
        org_id = (await session.execute(_ORG_OF, {"search_id": search_id})).scalar_one_or_none()
        if org_id is None:
            raise _fail(f"No search {search_id!r}.")
        request = await request_cancel(session, org_id, search_id, keep_results=keep_results)
        await session.commit()
    await announce_cancel(RedisCoordination(get_redis()), org_id, search_id, request)
    return request.was


@search_app.command("submit")
def search_submit(
    category: Annotated[str, typer.Argument(help="Business type, e.g. 'dentist'. Comma-separate several.")],
    org: Annotated[str, typer.Option(help="Organisation id or name, as stored in Postgres.")],
    region: Annotated[str, typer.Option(help="Place name ('Sydney NSW') or 'lat,lng'.")],
    radius: Annotated[str | None, typer.Option(help="Radius around the region centre, e.g. '25km'.")] = None,
    limit: Annotated[int | None, typer.Option(help="Keep only the top N leads by confidence.")] = None,
    crawl: Annotated[bool, typer.Option(help="Crawl each business website for emails and phones.")] = True,
    min_confidence: Annotated[float, typer.Option(help="Drop records below this confidence (0-1).")] = DEFAULT_MIN_CONFIDENCE,
    include_personal: Annotated[bool, typer.Option("--include-personal", help="Keep personal-looking emails.")] = False,
    icp: Annotated[str | None, typer.Option(help="Your ideal customer in plain words; scores each lead.")] = None,
    offer: Annotated[str | None, typer.Option(help="What you sell, used when drafting openers.")] = None,
    tone: Annotated[str, typer.Option(help="Tone for the drafted openers.")] = DEFAULT_TONE,
    verify: Annotated[bool, typer.Option("--verify", help="Check every email with the verifier.")] = False,
    only_verified: Annotated[bool, typer.Option("--only-verified", help="Keep only accepted emails. Implies --verify.")] = False,
) -> None:
    """Queue a search for the workers and print its id."""
    if icp and not crawl:
        raise _fail("Scoring needs the website text, so it cannot be combined with --no-crawl")
    search = Search(
        category=category,
        region=region,
        radius_km=parse_radius(radius) if radius else None,
        min_confidence=min_confidence,
        limit=limit,
        crawl=crawl,
        include_personal=include_personal,
        icp=icp,
        offer=offer,
        tone=tone,
        verify=verify,
        only_verified=only_verified,
    )
    typer.echo(asyncio.run(_closing(_submit(org, search))))


async def _grant(org: str, amount: int, reason: str) -> int:
    async with get_session_factory()() as session:
        org_id = await _org_id(session, org)
        await credits.grant(session, org_id, amount, reason=reason)
        after = await credits.balance(session, org_id)
        await session.commit()
    return after.balance


@search_app.command("grant")
def search_grant(
    org: Annotated[str, typer.Argument(help="Organisation id, name, or a member's email address.")],
    amount: Annotated[int, typer.Argument(min=1, help="Credits to add.")],
    reason: Annotated[str, typer.Option(help="Recorded in the ledger.")] = "",
) -> None:
    """Add credits to an organisation's Postgres ledger, so the workers can run its searches."""
    typer.echo(f"Granted {amount} credits; balance {asyncio.run(_closing(_grant(org, amount, reason)))}")


@search_app.command("status")
def search_status(search_id: Annotated[str, typer.Argument(help="Search id (srch_...).")]) -> None:
    """Show a search's status and its tasks by stage and state."""
    asyncio.run(_closing(_status(search_id)))


@search_app.command("cancel")
def search_cancel(
    search_id: Annotated[str, typer.Argument(help="Search id (srch_...).")],
    discard: Annotated[bool, typer.Option("--discard", help="Delete the leads found so far.")] = False,
) -> None:
    """Cancel a queued or running search. Leads found so far are kept unless --discard."""
    was = asyncio.run(_closing(_cancel(search_id, keep_results=not discard)))
    typer.echo(f"Cancelling {search_id} (was {was})" if was else f"{search_id} is not queued or running.")
