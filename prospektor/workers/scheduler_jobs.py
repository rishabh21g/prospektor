"""The scheduler's jobs and the rule every run obeys: one run of a job at a time.

Built: the reconciler, the reapers, the settlement of searches that ended unsettled, the ledger
check, lead-partition upkeep, export upkeep, the suppression purge and the purge of deleted
organisations. A job is idempotent and bounded per run; the sweeps themselves
are in `prospektor/storage/sweeps.py`.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.core import credits
from prospektor.db.partitions import PARTITIONED_TABLES, ensure_upcoming_partitions
from prospektor.integrations import pull as sync_pull
from prospektor.lake import jobs as lake_jobs
from prospektor.lake.layout import Lake
from prospektor.sources.base import Country
from prospektor.sources.registry import default_registry
from prospektor.storage import org_purge, suppression_purge, sweeps
from prospektor.storage.objects import ObjectStore, get_object_store, org_exports_prefix
from prospektor.storage.redis import CANCEL_TTL_MS, Coordination, cancel_key
from prospektor.tasks import Message
from prospektor.workers import exports, graph
from prospektor.workers.dispatch import gather_bounded, send_keys

logger = logging.getLogger(__name__)

JOB_TASK = "scheduled.job"
JOB_QUEUE = "scheduled"
RECONCILE = "reconcile"

# The lock outlives the run's own timeout, so a run is cancelled before its lock can lapse.
LOCK_SLACK_S = 5
LAST_RUN_TTL_MS = 7 * 24 * 60 * 60 * 1000
SETTLE_CONCURRENCY = 8
# A search the reaper winds down keeps its results.
CANCEL_KEEP = "keep"
# What `api` enqueues for a confirmed removal request, with `{entry_id}`.
SUPPRESSION_PURGE = "suppression.purge"
# The clock's own daily job: nothing enqueues it for one org.
ORG_PURGE = "org.purge"
ORGS_PER_RUN = 20

Counts = dict[str, int]


class JobMessage(Message):
    """`{job, args}` on `scheduled`. A job crosses orgs, so `org_id` is empty."""

    org_id: str = ""
    job: str
    args: dict[str, Any] = {}


class SchedulerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    reconcile_interval_s: int = 30
    # Bulk sources ingested whole into the lake, and for which countries. Empty: nothing is ingested,
    # and searches read Overture alone (it is extracted per region by the search itself).
    lake_sources: str = ""
    lake_countries: str = ""
    lake_cache_dir: Path = Path("/cache/lake")
    # An ingest does not start, or go on to its sort, with less than this free on the lake's disk.
    lake_min_free_gb: int = 10


@dataclass(frozen=True)
class JobContext:
    sessions: async_sessionmaker[AsyncSession]
    store: Coordination
    # The rows a task that ran out of attempts still warrants (a failed crawl still gets its merge).
    failure_successors: sweeps.FailureSuccessors | None = graph.failure_successors
    # Where export files live; None is the store the environment names.
    objects: ObjectStore | None = None
    now: Callable[[], float] = time.time


@dataclass(frozen=True)
class Job:
    name: str
    interval_s: float
    max_run_s: float
    run: Callable[..., Awaitable[Counts]]
    # False: a run that fails, or is killed, waits for its interval like one that succeeded.
    refire_after_failure: bool = True


def job_lock_key(name: str, args: dict[str, Any] | None = None) -> str:
    """One lock per job; a run with arguments is locked on them, so two different ones run side by side."""
    suffix = f":{json.dumps(args, sort_keys=True, separators=(',', ':'))}" if args else ""
    return f"pk:sched:job:{name}{suffix}"


def last_run_key(name: str) -> str:
    """When the last successful run started, in epoch seconds."""
    return f"pk:sched:last:{name}"


async def reconcile(ctx: JobContext) -> Counts:
    """Re-send what Postgres says is owed: the four sweeps, then their messages."""
    found = await sweeps.reconcile(ctx.sessions, failure_successors=ctx.failure_successors)
    await send_keys(found.send)
    return {
        "expired_requeued": len(found.expired.requeued),
        "expired_failed": len(found.expired.failed),
        "orphans": len(found.orphans),
        "pumped": len(found.pumped),
        "finalizers": len(found.finalizers),
    }


async def reap(ctx: JobContext) -> Counts:
    """Wind down searches past their deadline or stalled; running tasks stop on the cancel flag."""
    found = await sweeps.reap(ctx.sessions)
    reaped = [*found.deadline, *found.stalled.reaped]
    # Set only if absent: a user's own cancellation keeps the flag it wrote.
    flags = (ctx.store.acquire(cancel_key(search.search_id), CANCEL_KEEP, CANCEL_TTL_MS) for search in reaped)
    await asyncio.gather(send_keys(found.send), gather_bounded(flags))
    return {
        "deadline": len(found.deadline),
        "stalled": len(found.stalled.reaped),
        "resent": len(found.stalled.resend),
    }


async def settle_unsettled(ctx: JobContext) -> Counts:
    """Settle searches that ended without it. Each on a session of its own."""
    async with ctx.sessions() as session:
        found = await credits.unsettled_searches(session)

    async def settle(search_id: str) -> bool:
        async with ctx.sessions() as session, session.begin():
            return await credits.settle_search(session, search_id) is not None

    settled = await gather_bounded((settle(search_id) for search_id in found), limit=SETTLE_CONCURRENCY)
    return {"unsettled": len(found), "settled": sum(settled)}


async def check_ledger(ctx: JobContext) -> Counts:
    """Compare every org's running totals with its ledger. A difference is reported, never corrected."""
    async with ctx.sessions() as session:
        drifts = await credits.verify_balances(session)
    for drift in drifts:
        logger.error(
            "org %s: balance %s and reserved %s, but the ledger says %s and %s",
            drift.org_id, drift.balance, drift.reserved, drift.ledger_balance, drift.ledger_reserved,
        )  # fmt: skip
    return {"orgs_with_drift": len(drifts)}


async def create_partitions(ctx: JobContext) -> Counts:
    """This month's and the next three months' lead partitions; a row in a DEFAULT partition is an error."""
    async with ctx.sessions() as session, session.begin():
        connection = await session.connection()
        await connection.run_sync(ensure_upcoming_partitions)
        strays = 0
        for table in PARTITIONED_TABLES:
            if (await session.execute(text(f"SELECT EXISTS (SELECT 1 FROM {table}_default)"))).scalar():
                logger.error("%s_default holds rows: a monthly partition was missing", table)
                strays += 1
    return {"default_partitions_with_rows": strays}


async def resend_exports(ctx: JobContext) -> Counts:
    """Re-send `export.build` for exports open over 10 minutes; fail those open over an hour."""
    return await exports.resend_stalled(ctx.sessions, datetime.fromtimestamp(ctx.now(), UTC))


async def expire_exports(ctx: JobContext) -> Counts:
    """Delete export files past their 7 days and set their rows `expired`."""
    return await exports.expire_files(ctx.sessions, ctx.objects or get_object_store(), datetime.fromtimestamp(ctx.now(), UTC))


async def purge_suppressed(ctx: JobContext, entry_id: int | None = None) -> Counts:
    """Remove stored values a suppression entry covers.

    With an entry: what `api` asks for when a removal request is confirmed. Without: every global
    entry, the daily net for a message that was lost and for entries confirmed before this job existed.
    """
    async with ctx.sessions() as session, session.begin():
        purged = await suppression_purge.purge(session, entry_id)
    return {
        "contacts": sum(purged.contacts.values()),
        "orgs": len(purged.contacts),
        "leads": purged.leads,
        "verification_cache": purged.verifications,
        "site_cache": purged.sites,
    }


async def purge_orgs(ctx: JobContext) -> Counts:
    """Delete what organisations soft-deleted 30 days ago still hold.

    One org after another, in batches: the rows are in tables the API is reading. An org whose
    purge is cut short, or that another run holds, is taken up again by the next run.
    """
    async with ctx.sessions() as session:
        due = await org_purge.due(session, limit=ORGS_PER_RUN)
    objects = ctx.objects or get_object_store()
    counts = {"due": len(due), "purged": 0, "leads": 0, "searches": 0}
    for org_id in due:
        # Files first: a row that named a file no longer there is harmless, the reverse is a leak.
        await objects.delete_prefix(org_exports_prefix(org_id))
        purged = await org_purge.purge(ctx.sessions, org_id)
        counts["purged"] += purged.done
        counts["leads"] += purged.leads
        counts["searches"] += purged.searches
    return counts


async def pull_integrations(ctx: JobContext) -> Counts:
    """Open today's inbound run for every connection that can be polled."""
    return await sync_pull.schedule(ctx.sessions, datetime.fromtimestamp(ctx.now(), UTC))


def _listed(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


async def refresh_sources(ctx: JobContext, settings: SchedulerSettings | None = None) -> Counts:
    """Bring the newest release of each configured bulk source into the lake.

    Overture is never ingested here: a search extracts the region it needs. A source that is not
    configured, or needs a credential the deployment lacks, is left out and searches go on without it.
    """
    settings = settings or SchedulerSettings()
    registry = default_registry()
    names = [name for name in _listed(settings.lake_sources) if name in registry.names() and name != "overture"]
    countries = [Country(code=code.upper()) for code in _listed(settings.lake_countries)]
    if not names or not countries:
        return {"checked": 0}
    connectors = [registry.get(name) for name in names]
    return await lake_jobs.refresh(
        ctx.sessions, connectors, countries, Lake(settings.lake_cache_dir), min_free_bytes=settings.lake_min_free_gb << 30
    )


def build_jobs(settings: SchedulerSettings | None = None) -> dict[str, Job]:
    settings = settings or SchedulerSettings()
    jobs = (
        Job(RECONCILE, settings.reconcile_interval_s, 60, reconcile),
        Job("reap", 5 * 60, 240, reap),
        Job("settle_unsettled", 5 * 60, 120, settle_unsettled),
        Job("check_ledger", 24 * 60 * 60, 300, check_ledger),
        Job("create_partitions", 24 * 60 * 60, 60, create_partitions),
        Job("resend_exports", 5 * 60, 60, resend_exports),
        Job("expire_exports", 24 * 60 * 60, 300, expire_exports),
        Job(SUPPRESSION_PURGE, 24 * 60 * 60, 300, purge_suppressed),
        # One run a day per connection, whichever tick opens it: asked four times so no day is missed.
        Job("sync_pull", 6 * 60 * 60, 300, pull_integrations),
        Job(ORG_PURGE, 24 * 60 * 60, 600, purge_orgs),
        # A whole release of a source: hours, not seconds, on the first run. A failed run is not put
        # back on the queue a minute later: each attempt downloads and stages gigabytes.
        Job("refresh_sources", 24 * 60 * 60, 6 * 60 * 60, refresh_sources, refire_after_failure=False),
    )
    return {job.name: job for job in jobs}


async def run_job(ctx: JobContext, job: Job, args: dict[str, Any] | None = None) -> Counts | None:
    """Run `job` unless a run of it, with these arguments, is in flight. Returns its counts, or None when skipped.

    A run with arguments is one piece of asked-for work, not the periodic run: it does not move the
    time the clock counts the next periodic run from.
    """
    run_id = uuid.uuid4().hex
    lock = job_lock_key(job.name, args)
    if not await ctx.store.acquire(lock, run_id, int((job.max_run_s + LOCK_SLACK_S) * 1000)):
        logger.info("job %s is still running; this run is skipped", job.name)
        return None
    started = ctx.now()
    try:
        if not args and not job.refire_after_failure:
            await ctx.store.put(last_run_key(job.name), str(started), LAST_RUN_TTL_MS)
        async with asyncio.timeout(job.max_run_s):
            counts = await job.run(ctx, **(args or {}))
        if not args:
            await ctx.store.put(last_run_key(job.name), str(started), LAST_RUN_TTL_MS)
        logger.info("job %s finished in %.2f s: %s", job.name, ctx.now() - started, counts)
        return counts
    finally:
        await ctx.store.release(lock, run_id)
