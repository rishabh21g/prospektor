"""`worker-search`: plan, resolve, merge, finalize and the cancellation, on the `search` queue.

`prospektor-worker --queues search --module prospektor.workers.search`
"""

import asyncio
import dataclasses
import logging

from sqlalchemy import text

from prospektor import tasks
from prospektor.core import credits
from prospektor.db import org_sessions
from prospektor.discovery.categories import UnknownCategory
from prospektor.discovery.geocode import RegionNotFound
from prospektor.pipeline.events import (
    Event,
    RulesApplied,
    SearchFinished,
    SourceSkipped,
    StageCompleted,
    StageProgress,
    StageStarted,
)
from prospektor.pipeline.models import Search
from prospektor.pipeline.ports import Events, Ports
from prospektor.pipeline.stages.crawl import crawlable
from prospektor.pipeline.stages.finalize import finalize, summary_of
from prospektor.pipeline.stages.merge import merge
from prospektor.pipeline.stages.plan import plan
from prospektor.pipeline.stages.resolve import resolve
from prospektor.pipeline.stages.website import org_scoped
from prospektor.storage import discovery, task_store
from prospektor.storage.events import PgEvents
from prospektor.storage.protocol import FINALIZE, stage_kind, stage_spec
from prospektor.storage.scratch import KvScratch, places_key
from prospektor.storage.searches import OPEN, SearchRepo, task_result
from prospektor.tasks import TaskMessage
from prospektor.websearch.settings import lookups_per_search
from prospektor.workers import graph
from prospektor.workers.discover import discover_page, live_sources
from prospektor.workers.runtime import get_runtime
from prospektor.workers.stage import Done, Fatal, Settled, TaskContext, run_stage

logger = logging.getLogger(__name__)

# `plan` may download the region's Overture extract on first use, so it gets resolve's timeout and a heartbeat.
_PLAN_SPEC = stage_spec("plan").model_copy(update={"timeout": stage_spec("resolve").timeout, "heartbeat": True})

_OPEN_TASKS = text("""
SELECT EXISTS (SELECT 1 FROM search_tasks
                WHERE search_id = :search_id AND stage <> 'finalize'
                  AND state IN ('pending','queued','running'))
""")

_FAILED_START = text("""
SELECT error_code, error_message FROM search_tasks
 WHERE search_id = :search_id AND lead_id = '' AND stage IN ('plan','resolve') AND state = 'failed'
 ORDER BY stage LIMIT 1
""")

_SEARCH_STATE = text("SELECT status, cancel_keep_results FROM searches WHERE id = :search_id AND org_id = :org_id")

_DELETE_LEADS = text("DELETE FROM leads WHERE search_id = :search_id AND org_id = :org_id")

# The other leads on this lead's URL that were given no task: the crawl was this lead's (graph.after_resolve).
_FOLLOWERS = text("""
SELECT l.id FROM leads l
 WHERE l.search_id = :search_id AND l.org_id = :org_id AND l.website = :website AND l.id <> :lead_id
   AND NOT EXISTS (SELECT 1 FROM search_tasks t WHERE t.search_id = l.search_id AND t.lead_id = l.id)
 ORDER BY l.position
""")

_CRAWL_PROGRESS = text("""
SELECT count(*) AS total,
       count(*) FILTER (WHERE state IN ('succeeded','failed','skipped','cancelled')) AS done,
       count(*) FILTER (WHERE state = 'failed' OR result->>'status' = 'error') AS failed
  FROM search_tasks WHERE search_id = :search_id AND stage = 'crawl'
""")

_rebuild_scratch = asyncio.Lock()


class _Scratch(KvScratch):
    """The postcode map, recomputed from the places when its key is gone."""

    def __init__(self, ctx: TaskContext, repo: SearchRepo):
        super().__init__(ctx.runtime.scratch_store)
        self._ctx = ctx
        self._repo = repo

    async def postcodes(self, search_id: str) -> dict[str, set[str]]:
        found = await super().postcodes(search_id)
        if found or await self._store.get(places_key(search_id)) is not None:
            return found
        # One rebuild at a time in this process; the rest find the key the first one wrote.
        async with _rebuild_scratch:
            if await self._store.get(places_key(search_id)) is None:
                found = await self._rebuild(search_id)
                await self.save_postcodes(search_id, found)
                return found
        return await super().postcodes(search_id)

    async def _rebuild(self, search_id: str) -> dict[str, set[str]]:
        the_plan = await self._repo.load_plan(search_id)
        if the_plan is None:
            return {}
        places = self._ctx.runtime.places
        release = the_plan.release_for(places.source)
        return await asyncio.to_thread(places.place_postcodes, the_plan.region.bbox, release)


class _PromptEvents:
    """plan's events, committed and announced one by one, not when the task ends.

    The download that may follow `stage.started` takes about a minute, and an uncommitted `seq`
    holds the search's row lock meanwhile (storage/events.py). A retried plan emits them again.
    """

    def __init__(self, ctx: TaskContext, events: Events):
        self._ctx = ctx
        self._events = events

    async def emit(self, search_id: str, event: Event) -> None:
        await self._events.emit(search_id, event)
        await self._ctx.session.commit()
        for target, payload in self._ctx.events.drain():
            try:
                await self._ctx.runtime.progress.publish(target, payload)
            except Exception:
                # The stream re-reads Postgres on a timer, so a missed announcement is only late.
                logger.warning("event for %s was stored but not announced", target, exc_info=True)


async def _plan(ctx: TaskContext) -> Done | Settled:
    admission = await task_store.start_search(ctx.session, ctx.held, ctx.runtime.protocol)
    # The org's admission lock ends here, before any slow work.
    await ctx.session.commit()
    if admission.outcome == "deferred":
        return Settled(send=[admission.resend] if admission.resend else [])
    if admission.outcome == "stopped":
        return Settled()

    repo = SearchRepo(ctx.session, ctx.org_id)
    search = await repo.load(ctx.search_id)
    ports = await ctx.ports()
    try:
        the_plan = await plan(search, dataclasses.replace(ports, events=_PromptEvents(ctx, ports.events)))
    except RegionNotFound as error:
        raise Fatal("region_not_found", str(error)) from error
    except UnknownCategory as error:
        raise Fatal("unknown_category", str(error)) from error
    except ValueError as error:
        # A request no retry can mend, such as coordinates without a radius.
        raise Fatal("invalid_request", str(error)) from error
    await repo.save_plan(search.id, the_plan)
    return Done(successors=graph.after_plan(search.id, live_sources(search, ctx.runtime.sources)))


async def _lead_facts(search: Search, ports: Ports) -> list[graph.LeadFacts]:
    need_text = bool(search.icp)
    facts = []
    for lead in await ports.leads.list(search.id):
        site = lead.website if crawlable(lead) else None
        cached = bool(search.crawl and site and await ports.sites.get(site, need_text=need_text))
        facts.append(
            graph.LeadFacts(
                lead_id=lead.id, website=site, domain=lead.domain, has_emails=bool(lead.emails), cached=cached,
                searchable=lead.website is None and not org_scoped(lead),
            )
        )
    return facts


async def _resolve(ctx: TaskContext) -> Done:
    repo = SearchRepo(ctx.session, ctx.org_id)
    search = await repo.load(ctx.search_id)
    the_plan = await repo.load_plan(search.id)
    if the_plan is None:
        raise Fatal("plan_missing", "The search has no plan to resolve.")
    await repo.enter(search.id, "discovering")
    # What the live sources returned for this search: resolved with the bulk records, then dropped.
    pages = await discovery.stored(ctx.session, ctx.org_id, search.id)
    ports = await ctx.ports(releases=the_plan.releases, connections=discovery.connections_of(pages))
    for source in discovery.failed_sources(pages):
        await ports.events.emit(search.id, SourceSkipped(source=source, reason="it kept failing; the search went on without the rest"))
    # The heavy stage: a bounded number at once per process.
    async with ctx.runtime.heavy:
        outcome = await resolve(search, the_plan, ports, live=discovery.records_of(pages))
    if pages:
        await discovery.clear(ctx.session, ctx.org_id, search.id)
    await repo.record_resolved(search.id, found=outcome.found, leads=len(outcome.lead_ids))

    facts = await _lead_facts(search, ports)
    successors = graph.after_resolve(search, facts, site_lookups=lookups_per_search())
    await repo.enter(search.id, "processing")
    crawls = sum(1 for task in successors if task.stage == "crawl")
    cached = len({lead.website for lead in facts if lead.cached})
    if crawls:
        await ports.events.emit(search.id, StageStarted(stage="crawl", total=crawls, cached=cached))
    counts = {"leads": len(facts), "crawl_total": crawls, "crawl_cached": cached}
    # Last, so the org row is locked only until this task commits: the whole balance may be held until here.
    await credits.trim_reservation(ctx.session, search.id, len(facts))
    return Done(result=task_result(outcome), successors=successors, counts=counts)


async def _followers(ctx: TaskContext, website: str | None) -> list[str]:
    if not website:
        return []
    owner = {"search_id": ctx.search_id, "org_id": ctx.org_id, "lead_id": ctx.lead_id, "website": website}
    return list((await ctx.session.execute(_FOLLOWERS, owner)).scalars())


async def _crawl_progress(ctx: TaskContext) -> None:
    """Crawl progress is stored by the merge that follows a crawl: the crawl role writes no event."""
    if not await ctx.allow_progress(ctx.search_id, "crawl"):
        return
    row = (await ctx.session.execute(_CRAWL_PROGRESS, {"search_id": ctx.search_id})).one()
    if row.total:
        # The throttle was taken above, so this emitter asks no second time.
        events = PgEvents(ctx.session, ctx.org_id, publish=ctx.events.add)
        await events.emit(ctx.search_id, StageProgress(stage="crawl", done=row.done, total=row.total, failed=row.failed))


async def _merge(ctx: TaskContext) -> Done:
    repo = SearchRepo(ctx.session, ctx.org_id)
    search = await repo.load(ctx.search_id)
    ports = await ctx.ports(scratch=_Scratch(ctx, repo))
    crawl_failed = bool(ctx.held.input.get("crawl_failed"))
    outcome = await merge(search, ctx.lead_id, ports, crawl_failed=crawl_failed)

    lead = await ports.leads.get(search.id, ctx.lead_id)
    shared = lead is not None and search.crawl and crawlable(lead)
    successors = graph.after_merge(
        search,
        ctx.lead_id,
        has_emails=bool(lead and lead.emails),
        crawl_failed=crawl_failed,
        followers=await _followers(ctx, lead.website if shared else None),
    )
    await _crawl_progress(ctx)
    return Done(result=task_result(outcome), successors=successors)


def _next_plan(ctx: TaskContext):
    """finalize's last step: the org's oldest queued search starts now, not on its next retry."""

    async def send_next() -> None:
        async with ctx.sessions() as session:
            waiting = await task_store.next_queued_plan(session, ctx.org_id)
            await session.commit()
        if waiting:
            await ctx.runtime.send([waiting])

    return send_next


async def _finalize(ctx: TaskContext) -> Done | Settled:
    session, search_id = ctx.session, ctx.search_id
    scope = {"search_id": search_id, "org_id": ctx.org_id}
    # A cancelled or reaped search still has tasks running: wait for them, a lease bounds it.
    if (await session.execute(_OPEN_TASKS, scope)).scalar_one():
        again = await task_store.release(session, ctx.held, defer=ctx.runtime.finalize_defer)
        return Settled(send=[again] if again else [])

    state = (await session.execute(_SEARCH_STATE, scope)).one()
    if state.status not in OPEN:
        return Done(then=_next_plan(ctx))
    repo = SearchRepo(session, ctx.org_id)
    await repo.enter(search_id, "finalizing")
    the_plan = await repo.load_plan(search_id)
    failed = (await session.execute(_FAILED_START, scope)).first()
    ports = await ctx.ports(releases=the_plan.releases if the_plan else None)
    cancelling = state.status == "cancelling"

    if failed or (the_plan is None and not cancelling):
        code = (failed.error_code if failed else None) or "plan_missing"
        text_ = (failed.error_message if failed else None) or "The search could not be planned."
        await repo.fail(search_id, code, text_)
        await ports.events.emit(search_id, SearchFinished(status="failed"))
    elif cancelling and (the_plan is None or state.cancel_keep_results is False):
        await session.execute(_DELETE_LEADS, scope)
        await repo.finish(search_id, "cancelled", {}, leads=0)
        await ports.events.emit(search_id, SearchFinished(status="cancelled"))
    else:
        await _finish_with_leads(ctx, repo, ports, the_plan, "partial" if cancelling else "done")
    return Done(then=_next_plan(ctx))


async def _finish_with_leads(ctx: TaskContext, repo: SearchRepo, ports: Ports, the_plan, status: str) -> None:
    search = await repo.load(ctx.search_id)
    tally = await repo.tally(search.id)
    removed = tally.removed
    if removed:
        rules = RulesApplied(
            suppressed_leads=removed.leads,
            suppressed_emails=removed.suppressed_emails,
            personal_emails=removed.personal_emails,
        )
        await ports.events.emit(search.id, rules)
    if search.verifies and tally.verification:
        counts = {
            "looked_up": tally.verified("verifier"),
            "cached": tally.verified("cache"),
            "failed": tally.verified("failed"),
        }
        await ports.events.emit(search.id, StageCompleted(stage="verify", counts=counts))
    # A paid step skipped because the platform's provider refused: the leads are kept, the search is `partial`.
    unavailable = await repo.unavailable(search.id) if status == "done" else []
    status = "partial" if unavailable else status
    result = await finalize(search, the_plan, tally, ports, status=status)
    counters = result.model_dump(mode="json", exclude={"leads", "region", "categories", "found"})
    counters["verify_skipped_budget"] = await repo.budget_skips(search.id)
    if search.find_emails:
        counters["emails_found"] = await repo.found_emails(search.id)
        counters["find_skipped_budget"] = await repo.budget_skips(search.id, "find_skipped_budget")
    await repo.finish(
        search.id, status, summary_of(result) | counters, leads=len(result.leads),
        error_code=unavailable[0] if unavailable else None,
    )  # fmt: skip


@tasks.task("search.run")
async def run_search(message: TaskMessage) -> None:
    await run_stage(message, _plan, spec=_PLAN_SPEC)


@tasks.task("search.stage")
async def run_search_stage(message: TaskMessage) -> None:
    bodies = {"resolve": _resolve, "discover": discover_page, FINALIZE: _finalize}
    body = bodies.get(stage_kind(message.stage))
    if body is None:
        # `resolve_live` is not a stage: live pages are fetched before `resolve`, which takes them all.
        logger.error("stage %s is not built; message dropped", message.stage)
        return
    await run_stage(message, body)


@tasks.task("lead.merge")
async def merge_lead(message: TaskMessage) -> None:
    await run_stage(message, _merge)


@tasks.task("search.cancel")
async def cancel_search(message: TaskMessage) -> None:
    """Cancel what has not started and make `finalize` runnable. A no-op unless the search is `cancelling`."""
    runtime = get_runtime()
    async with org_sessions(runtime.sessions, message.org_id)() as session:
        cancelled = await task_store.cancel_open_tasks(session, message.search_id)
        await session.commit()
    if cancelled.finalize:
        await runtime.send([cancelled.finalize])

