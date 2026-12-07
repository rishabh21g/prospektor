"""The `discover:<source>:<n>` task of `worker-search`: one page of a live source per task.

Whether the source may run is asked again here, whatever the API said at submit: the key or the
owner's acknowledgement may have gone since. A source that may not run, or stops, never fails the
search: `resolve` follows with what is stored.
"""

import logging
from collections.abc import Sequence

from prospektor.core.crypto import DecryptError, KeyRingError
from prospektor.core.keys import deployment_key
from prospektor.pipeline.events import SearchWarning, SourceSkipped
from prospektor.pipeline.models import Search
from prospektor.pipeline.stages.discover import Page, discover
from prospektor.sources.credentials import open_key
from prospektor.sources.enablement import REASONS, OrgSourceState, refusal
from prospektor.sources.registry import Registry
from prospektor.sources.spec import Capability
from prospektor.storage import discovery, org_sources, source_usage
from prospektor.storage.searches import SearchRepo
from prospektor.workers import graph
from prospektor.workers.stage import Done, Fatal, TaskContext

logger = logging.getLogger(__name__)

REJECTED = "source_rejected"


def live_sources(search: Search, registry: Registry) -> list[str]:
    """The live discovery sources the request named, in the order they run."""
    return [
        name
        for name in dict.fromkeys(search.sources or ())
        if name in registry.names()
        and registry.get(name).spec.kind == "live"
        and Capability.DISCOVER in registry.get(name).spec.capabilities
    ]


def _next(ctx: TaskContext, live: Sequence[str], source: str, page: int, *, more: bool) -> list:
    return graph.after_discover(ctx.search_id, live, source, page, more=more)


async def _credential(ctx: TaskContext, connector: object, state: OrgSourceState) -> str | None:
    """The organisation's own key when it stored one, else the deployment's (refusal let only those through)."""
    if not state.connected:
        return deployment_key(connector.spec.credential)
    held = await org_sources.connection(ctx.session, ctx.org_id, state.connection_id)
    return open_key(ctx.runtime.key_ring(), held)


async def discover_page(ctx: TaskContext) -> Done:
    source, number = discovery.source_and_page(ctx.key.stage)
    repo = SearchRepo(ctx.session, ctx.org_id)
    search = await repo.load(ctx.search_id)
    plan = await repo.load_plan(search.id)
    if plan is None:
        raise Fatal("plan_missing", "The search has no plan to discover for.")
    await repo.enter(search.id, "discovering")
    registry = ctx.runtime.sources
    live = live_sources(search, registry)
    events = (await ctx.ports()).events

    async def without(reason: str) -> Done:
        await events.emit(search.id, SourceSkipped(source=source, reason=reason))
        return Done(successors=_next(ctx, live, source, number, more=False))

    if source not in live:
        return await without("it is not a source this search can use")
    connector = registry.get(source)
    state = await org_sources.state(ctx.session, ctx.org_id, source)
    used = await source_usage.month_calls(ctx.session, ctx.org_id, source)
    refused = refusal(
        connector.spec, state, available=registry.enabled(source), named=True,
        budget=(search.source_budgets or {}).get(source), month_calls=used,
    )  # fmt: skip
    if refused:
        return await without(REASONS[refused])

    stored = await discovery.page(ctx.session, ctx.org_id, search.id, source, number - 1) if number else None
    previous = Page.model_validate(stored) if stored else None
    if number and (previous is None or previous.resume_token is None):
        # The page before this one was purged or was the last: there is nothing to continue from.
        return Done(successors=_next(ctx, live, source, number, more=False))
    try:
        credential = await _credential(ctx, connector, state)
    except (KeyRingError, DecryptError, ValueError, AttributeError):
        logger.error("the stored key of %s could not be opened for %s", source, ctx.org_id)
        return await without("its stored key could not be opened")

    # A probe can take minutes: the search's row, which `enter` updated, is not kept locked meanwhile
    # (a cancel request writes to it).
    await ctx.session.commit()
    page = await discover(
        search, plan, connector, org_id=ctx.org_id, state=state, credential=credential, previous=previous,
        http=ctx.runtime.source_http(), month_calls=used,
    )  # fmt: skip
    # Counted with the page, so the month's sum holds what every stored page spent.
    earlier = previous or Page(source=source, connection_id="")
    await source_usage.record_calls(ctx.session, ctx.org_id, source, page.calls - earlier.calls, page.usd - earlier.usd)
    for warning in page.warnings:
        await events.emit(search.id, SearchWarning(code="source_incomplete", detail=warning))
    if page.rejected:
        await org_sources.checked(ctx.session, ctx.org_id, page.connection_id, error_code=REJECTED)
    if page.stopped:
        await events.emit(search.id, SourceSkipped(source=source, reason=page.stopped))
    if number:
        await discovery.forget_token(ctx.session, ctx.org_id, search.id, source, number - 1)
    result = page.model_dump(mode="json", exclude={"warnings"})
    return Done(result=result, successors=_next(ctx, live, source, number, more=page.resume_token is not None))
