"""`worker-enrich`: the email waterfall, the ICP score and the opener, on the `enrich` queue.

`prospektor-worker --queues enrich --module prospektor.workers.enrich`

A paid step whose provider is not there (no key, a refused key, an open circuit) is skipped and the
task says so in its result (`unavailable`): `finalize` ends the search `partial` with that code.
"""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from prospektor import tasks
from prospektor.ai.accounting import record_step
from prospektor.core import credits
from prospektor.db import set_org
from prospektor.pipeline.events import SourceSkipped
from prospektor.pipeline.finding import DomainFinder
from prospektor.pipeline.models import AiOutcome, Search
from prospektor.pipeline.ports import EmailFinds, Ports
from prospektor.pipeline.stages.enrich import enrich
from prospektor.pipeline.stages.opener import opener
from prospektor.pipeline.stages.score import score
from prospektor.sources.base import CallContext
from prospektor.sources.budget import Budget
from prospektor.storage.caches import PgFinderCache
from prospektor.storage.protocol import stage_spec
from prospektor.storage.searches import SearchRepo, task_result
from prospektor.tasks import TaskMessage
from prospektor.tasks.limits import Busy
from prospektor.verify.chain import VerifierChain
from prospektor.workers import ai_jobs, graph, place_enrich, providers  # noqa: F401  (ai_jobs: its task runs on this queue)
from prospektor.workers.runtime import source_off_key
from prospektor.workers.stage import Defer, Done, TaskContext, run_stage

SOURCE_OFF_TTL_MS = 24 * 3600 * 1000


async def _first_refusal(ctx: TaskContext, source: str) -> bool:
    """True for the one task of the search that reports the verifier's refusal."""
    try:
        return await ctx.runtime.keys.acquire(source_off_key(ctx.search_id, source), "1", SOURCE_OFF_TTL_MS)
    except Exception:
        return False


async def _claim(ctx: TaskContext, metric: str, units: int) -> bool:
    """The budget gate, committed on a session of its own: the search row is not held while a provider is asked."""
    async with ctx.sessions() as session, session.begin():
        await set_org(session, ctx.org_id)
        return await credits.claim(session, ctx.search_id, metric, units)


async def _verifier(ctx: TaskContext, search: Search, wanted: bool) -> tuple[Any, bool]:
    """The verifier behind its gate, and whether verification the search asked for is unavailable.

    A chain is gated link by link, and a link whose circuit is open is left out of this task's chain.
    None configured is not unavailable: the step is left out, as the API said at submit (`feature_unavailable`)."""
    verifier = ctx.runtime.verifier() if wanted else None
    if verifier is None:
        return None, False
    breaker = providers.circuit(ctx.runtime)
    open_links = [link for link in _links(verifier) if not await breaker.reason(link.name)]
    if not open_links:
        return None, search.verifies
    gated = [providers.GatedVerifier(link, providers.gate(ctx.runtime, link.name, "verify")) for link in open_links]
    return (gated[0] if len(gated) == 1 else VerifierChain(gated)), False


def _links(verifier: Any) -> tuple[Any, ...]:
    return verifier.links if isinstance(verifier, VerifierChain) else (verifier,)


def _refusals(verifier: Any, rejected: list[str]) -> dict[str, str]:
    """Each verifier that refused its key in this task, with the reason."""
    if isinstance(verifier, VerifierChain):
        return dict(verifier.refused)
    return {verifier.name: rejected[0]} if rejected else {}


def _finder(ctx: TaskContext, finders: Any) -> tuple[EmailFinds, ...]:
    """The task's chain: each provider behind its own gate, circuit and shared cache, in the given order."""
    deadline = datetime.now(UTC) + stage_spec(ctx.key.stage).lease
    breaker = providers.circuit(ctx.runtime)

    def link(finder: Any) -> EmailFinds:
        if getattr(finder, "guessed", False):
            return finder  # a guess is no provider call: nothing to gate, and nothing to cache
        call = CallContext(
            org_id=ctx.org_id, search_id=ctx.search_id, budget=Budget(finder.name), deadline=deadline,
            http=ctx.runtime.source_http(),
        )  # fmt: skip
        gated = providers.GatedFinder(finder, providers.finder_gate(ctx.runtime, finder), breaker)
        return DomainFinder(gated, PgFinderCache(ctx.session), call)

    return tuple(link(finder) for finder in (finders if isinstance(finders, tuple) else (finders,)))


async def _enrich(ctx: TaskContext) -> Done:
    search = await SearchRepo(ctx.session, ctx.org_id).load(ctx.search_id)
    finder = ctx.runtime.finder() if search.find_emails else None
    # A found address is verified before it is attached, so the finder needs the verifier too.
    verifier, unavailable = await _verifier(ctx, search, wanted=search.verifies or finder is not None)
    ports = await ctx.ports(verifier=verifier)
    ports = replace(
        ports,
        claim=lambda metric, units: _claim(ctx, metric, units),
        finder=_finder(ctx, finder) if finder and verifier else None,
    )
    # The organisation's own providers the search named; none named, none bound.
    ports = replace(ports, enrichers=place_enrich.enrichers(ctx, search))
    outcome = await enrich(search, ctx.lead_id, ports)
    if verifier and verifier.busy:
        raise Defer(verifier.busy.delay)
    rejected = ports.emails.rejected if ports.emails else []
    for name, reason in (_refusals(verifier, rejected) if verifier else {}).items():
        await providers.circuit(ctx.runtime).open(name, reason)
        if await _first_refusal(ctx, name):
            await ports.events.emit(search.id, SourceSkipped(source=name, reason=reason))
    if rejected:
        unavailable = unavailable or search.verifies
    await place_enrich.report(ctx, ports.events, search, outcome.source_stopped)
    result = task_result(outcome) | ({"unavailable": providers.VERIFIER_UNAVAILABLE} if unavailable else {})
    return Done(result=result, successors=graph.after_enrich(search, ctx.lead_id))


async def _record_ai(ctx: TaskContext, step: str, outcome: AiOutcome) -> None:
    """The step's tokens on the org's usage counters, in the task's transaction."""
    used = outcome.usage
    await record_step(ctx.session, ctx.org_id, step, used.provider, used.model, used.tokens)


async def _with_model(
    ctx: TaskContext, search: Search, step: str, work: Callable[[Ports], Awaitable[AiOutcome]]
) -> tuple[Ports, AiOutcome] | None:
    """Run a model stage behind the provider's gate. None: the provider refuses the platform's key."""
    runtime = ctx.runtime
    steps = runtime.ai()
    breaker = providers.circuit(runtime)
    if await breaker.reason(providers.MODEL):
        return None
    settings = providers.get_enrich_settings()
    watched = providers.WatchedModel(steps.client, providers.gate(runtime, providers.MODEL, "ai"), settings.ai_max_tokens)
    ports = await ctx.ports(ai=replace(steps, client=watched))
    try:
        outcome = await work(ports)
    except Busy as busy:
        raise Defer(busy.delay) from None
    except Exception as error:
        if not providers.is_refusal(error):
            raise
        await breaker.open(providers.MODEL, type(error).__name__)
        return None
    # A rate limit or a server error is worth the task's other attempts; on the last, the lead stays unscored.
    if watched.transient and ctx.held.attempts < ctx.held.max_attempts:
        raise watched.transient
    await _record_ai(ctx, step, outcome)
    return ports, outcome


# Not asked for, or no key in this deployment: the stage is left out.
_LEFT_OUT = Done(result=task_result(AiOutcome()))
_NO_MODEL = {"unavailable": providers.SCORING_UNAVAILABLE}


async def _score(ctx: TaskContext) -> Done:
    search = await SearchRepo(ctx.session, ctx.org_id).load(ctx.search_id)
    if not search.icp or ctx.runtime.ai() is None:
        return _LEFT_OUT
    ran = await _with_model(ctx, search, "score", lambda ports: score(search, ctx.lead_id, ports))
    if ran is None:
        return Done(result=_NO_MODEL)
    ports, outcome = ran
    lead = await ports.leads.get(search.id, ctx.lead_id)
    successors = graph.after_score(search, ctx.lead_id, icp_score=lead.icp_score if lead else None)
    return Done(result=task_result(outcome), successors=successors)


async def _opener(ctx: TaskContext) -> Done:
    search = await SearchRepo(ctx.session, ctx.org_id).load(ctx.search_id)
    if not search.icp or ctx.runtime.ai() is None:
        return _LEFT_OUT
    ran = await _with_model(ctx, search, "opener", lambda ports: opener(search, ctx.lead_id, ports))
    return Done(result=task_result(ran[1]) if ran else _NO_MODEL)


@tasks.task("lead.enrich")
async def enrich_lead(message: TaskMessage) -> None:
    await run_stage(message, _enrich)


@tasks.task("lead.score")
async def score_lead(message: TaskMessage) -> None:
    await run_stage(message, _score)


@tasks.task("lead.opener")
async def draft_opener(message: TaskMessage) -> None:
    await run_stage(message, _opener)
