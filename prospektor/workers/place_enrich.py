"""The customer-key step of `worker-enrich`: the org's `enrich_place` providers, bound to one task.

`pipeline.enriching.OrgEnricher` decides and asks; this module gives it Postgres and Redis. The
requests a lead may need are reserved in a transaction of their own, committed before the provider
is asked, so the caps hold however many lead tasks of a search run at once.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from prospektor.integrations import connections
from prospektor.integrations.registry import providers as integration_providers
from prospektor.pipeline.enriching import OrgEnricher
from prospektor.pipeline.events import SourceSkipped
from prospektor.pipeline.models import Search
from prospektor.pipeline.ports import Events
from prospektor.sources.credentials import open_key
from prospektor.sources.enablement import OrgSourceState, month_room
from prospektor.sources.enrichment import named
from prospektor.sources.spec import Capability
from prospektor.storage import org_sources, source_calls, source_usage
from prospektor.storage.protocol import stage_spec
from prospektor.tasks.limits import ProviderGate
from prospektor.workers.runtime import source_off_key
from prospektor.workers.stage import TaskContext

logger = logging.getLogger(__name__)

SOURCE_OFF_TTL_MS = 24 * 3600 * 1000
REJECTED = "source_rejected"


@dataclass
class _Caps:
    ctx: TaskContext
    source: str

    async def reserve(self, calls: int, *, search_cap: int, month_cap: int | None) -> str | None:
        ctx = self.ctx
        async with ctx.sessions() as session, session.begin():
            return await source_calls.reserve(
                session, ctx.org_id, ctx.search_id, self.source, calls, search_cap=search_cap, month_cap=month_cap
            )

    async def hand_back(self, calls: int) -> None:
        ctx = self.ctx
        if calls > 0:
            async with ctx.sessions() as session, session.begin():
                await source_calls.hand_back(session, ctx.org_id, ctx.search_id, self.source, calls)


@dataclass
class _Org:
    ctx: TaskContext
    connector: object

    @property
    def _source(self) -> str:
        return self.connector.spec.name

    async def state(self) -> tuple[OrgSourceState, int]:
        ctx = self.ctx
        state = await org_sources.state(ctx.session, ctx.org_id, self._source)
        capped = month_room(state, 0) is not None
        used = await source_usage.month_calls(ctx.session, ctx.org_id, self._source) if capped else 0
        return state, used

    async def credential(self, state: OrgSourceState) -> str:
        ctx = self.ctx
        ring = ctx.runtime.key_ring()
        if not getattr(self.connector, "shares_connection", False):
            return open_key(ring, await org_sources.connection(ctx.session, ctx.org_id, state.connection_id))
        # The integration's connection: opened, and refreshed under its row lock when it is about to expire.
        provider = integration_providers()[self.connector.spec.credential.provider]
        _, held = await connections.fresh(ctx.sessions, ring, provider, state.connection_id, datetime.now(UTC))
        credential = self.connector.credential(held)
        if not credential:
            raise ValueError("The connection holds no credential.")
        return credential

    async def rejected(self, state: OrgSourceState) -> None:
        # A shared connection's status is the integration's to keep: a push may still be served.
        if state.connection_id and not getattr(self.connector, "shares_connection", False):
            await org_sources.checked(self.ctx.session, self.ctx.org_id, state.connection_id, error_code=REJECTED)


def _gate(ctx: TaskContext, connector: object, name: str) -> ProviderGate:
    """One gate per provider and org in this process; its bucket is shared by every process."""
    key = f"{name}:{ctx.org_id}"
    if key not in ctx.runtime.gates:
        rate = connector.spec.rate_limit
        ctx.runtime.gates[key] = ProviderGate(
            key, ctx.runtime.limiter, per_second=rate.requests_per_second, concurrency=rate.concurrency
        )
    return ctx.runtime.gates[key]


def enrichers(ctx: TaskContext, search: Search) -> tuple[OrgEnricher, ...]:
    """The `enrich_place` sources the search named and this deployment has built. Nothing is read yet."""
    wanted = named(search.sources)
    if not wanted:
        return ()
    registry = ctx.runtime.sources
    deadline = datetime.now(UTC) + stage_spec(ctx.key.stage).lease
    bound = []
    for name in wanted:
        if name not in registry.names() or Capability.ENRICH_PLACE not in registry.get(name).spec.capabilities:
            continue
        connector = registry.get(name)

        async def switched_off(name: str = name) -> bool:
            try:
                return await ctx.runtime.keys.get(source_off_key(ctx.search_id, name)) is not None
            except Exception:
                return False

        bound.append(
            OrgEnricher(
                connector=connector, search=search, org_id=ctx.org_id, available=registry.enabled(name),
                org=_Org(ctx, connector), caps=_Caps(ctx, name), http=ctx.runtime.source_http(), deadline=deadline,
                slot=_gate(ctx, connector, name).slot, switched_off=switched_off,
            )  # fmt: skip
        )
    return tuple(bound)


async def report(ctx: TaskContext, events: Events, search: Search, stopped: Mapping[str, str]) -> None:
    """Say once per search why a source stopped, and leave the flag the search's later tasks read.

    Called after the stage: an event locks the search's row, which the budget gate must not wait on."""
    for source, reason in stopped.items():
        try:
            first = await ctx.runtime.keys.acquire(source_off_key(ctx.search_id, source), "1", SOURCE_OFF_TTL_MS)
        except Exception:
            first = False
        if first:
            await events.emit(search.id, SourceSkipped(source=source, reason=reason))
