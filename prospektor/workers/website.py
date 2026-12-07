"""`worker-enrich`: the `website` stage, on the `enrich` queue.

`prospektor-worker --queues enrich --module prospektor.workers.website`

A lead with no website is looked up with the platform's search provider; a site that can be tied
to the business is stored and handed to the crawl. Every other ending leaves the lead as it was.
"""

import logging

from prospektor import tasks
from prospektor.ai.client import AIUsage, InvalidOutput
from prospektor.ai.website import pick_website
from prospektor.core.models import Lead
from prospektor.pipeline.stages.website import Lookup, Pick, SearchWeb, WebsiteOutcome, find_website
from prospektor.storage.redis import Coordination
from prospektor.storage.searches import SearchRepo, task_result
from prospektor.tasks import TaskMessage
from prospektor.tasks.limits import Busy, ProviderGate
from prospektor.websearch.provider import Candidate, ProviderRefused, ProviderUnavailable, Query, SearchProvider
from prospektor.websearch.settings import WebsiteSearchSettings
from prospektor.websearch.settings import providers as search_providers
from prospektor.workers import graph, providers
from prospektor.workers.runtime import Runtime
from prospektor.workers.stage import Defer, Done, TaskContext, run_stage

logger = logging.getLogger(__name__)

LOOKUP_TTL_MS = 30 * 24 * 3600 * 1000  # the PRD's default for a provider cache; an ESTIMATE


def lookup_key(org_id: str, key: str) -> str:
    return f"pk:web:{org_id}:{key}"


class KeyedLookups:
    """`LookupCache` on Redis, per organisation. Unreadable reads as a miss; unwritable is logged."""

    def __init__(self, keys: Coordination, org_id: str):
        self._keys = keys
        self._org_id = org_id

    async def get(self, key: str) -> Lookup | None:
        try:
            stored = await self._keys.get(lookup_key(self._org_id, key))
            return Lookup.model_validate_json(stored) if stored else None
        except Exception:
            logger.warning("a website lookup could not be read from the cache", exc_info=True)
            return None

    async def put(self, key: str, lookup: Lookup) -> None:
        try:
            await self._keys.put(lookup_key(self._org_id, key), lookup.model_dump_json(), LOOKUP_TTL_MS)
        except Exception:
            logger.warning("a website lookup was not cached: a repeat asks the provider again", exc_info=True)


def _gate(runtime: Runtime, source: str) -> ProviderGate:
    """The process's gate for a search provider, kept with the other providers' (`providers.gate`)."""
    if source not in runtime.gates:
        settings = WebsiteSearchSettings()
        runtime.gates[source] = ProviderGate(
            source,
            runtime.limiter,
            per_second=settings.website_search_rate_per_s,
            concurrency=settings.website_search_concurrency,
        )
    return runtime.gates[source]


def _search(ctx: TaskContext, chain: list[SearchProvider]) -> SearchWeb:
    """The chain behind each provider's gate and circuit. The next is asked only when one failed."""
    runtime = ctx.runtime
    breaker = providers.circuit(runtime)

    async def ask(query: Query) -> tuple[str, list[Candidate]] | None:
        failed: ProviderUnavailable | None = None
        for provider in chain:
            if await breaker.reason(provider.name):
                continue
            try:
                async with _gate(runtime, provider.name).slot():
                    found = await provider.search(query, runtime.source_http())
            except Busy as busy:
                raise Defer(busy.delay) from None
            except ProviderRefused as refused:
                await breaker.open(provider.name, str(refused))
                continue
            except ProviderUnavailable as error:
                failed = error
                continue
            logger.info("website search: %s asked for a lead of %s", provider.name, ctx.search_id)
            return provider.name, found
        # A rate limit or a server error is worth the task's other attempts; on the last, no website.
        if failed and ctx.held.attempts < ctx.held.max_attempts:
            raise failed
        return None

    return ask


async def _picker(ctx: TaskContext) -> Pick | None:
    """The model behind its gate and circuit, as scoring reaches it. None: there is no model to ask."""
    runtime = ctx.runtime
    steps = runtime.ai()
    breaker = providers.circuit(runtime)
    if steps is None or await breaker.reason(providers.MODEL):
        return None
    settings = providers.get_enrich_settings()
    watched = providers.WatchedModel(steps.client, providers.gate(runtime, providers.MODEL, "ai"), settings.ai_max_tokens)

    async def pick(lead: Lead, candidates: tuple[Candidate, ...]) -> tuple[int, float] | None:
        try:
            answer = await pick_website(lead, candidates, watched, AIUsage(model=watched.model, provider=watched.provider))
        except Busy as busy:
            raise Defer(busy.delay) from None
        except InvalidOutput:
            return None  # an answer that cannot be read is no pick, and is not kept as one
        except Exception as error:
            if providers.is_refusal(error):
                await breaker.open(providers.MODEL, type(error).__name__)
                return None
            if ctx.held.attempts < ctx.held.max_attempts:
                raise
            return None
        return answer.choice, answer.confidence

    return pick


async def _website(ctx: TaskContext) -> Done:
    search = await SearchRepo(ctx.session, ctx.org_id).load(ctx.search_id)
    ports = await ctx.ports()
    lead = await ports.leads.get(search.id, ctx.lead_id)
    chain = search_providers()
    outcome = WebsiteOutcome(reason="off")
    if lead is not None and search.crawl and chain:
        outcome = await find_website(
            lead, search=_search(ctx, chain), cache=KeyedLookups(ctx.runtime.keys, ctx.org_id), pick=await _picker(ctx)
        )
    if outcome.website and ports.suppression.blocks_site(outcome.website):
        outcome = outcome.model_copy(update={"website": None, "domain": None, "reason": "suppressed"})
    if outcome.website:
        stored = await ports.leads.set_website(
            search.id, ctx.lead_id, website=outcome.website, domain=outcome.domain,
            source=outcome.source, method=outcome.method, confidence=outcome.confidence,
        )  # fmt: skip
        if not stored:
            outcome = outcome.model_copy(update={"website": None, "domain": None, "reason": "has_website"})
    successors = graph.after_website(
        search, ctx.lead_id, has_emails=bool(lead and lead.emails), url=outcome.website, domain=outcome.domain
    )
    return Done(result=task_result(outcome), successors=successors, counts={"crawl_total": 1} if outcome.website else {})


@tasks.task("lead.website", queue="enrich")
async def find_lead_website(message: TaskMessage) -> None:
    await run_stage(message, _website)
