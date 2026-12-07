"""One customer-key provider as a task asks it: allowed, under its caps, with the org's own credential.

This is the seam an `enrich_place` connector plugs into. Nothing is opened, reserved
or sent until a lead actually needs the provider, and then in this order: may the search use it,
is there room under the search's cap and the month's, then the credential, then the call.
"""

import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

import httpx

from prospektor.pipeline.models import Search
from prospektor.sources.base import CallContext
from prospektor.sources.budget import Budget
from prospektor.sources.enablement import REASONS, OrgSourceState, month_room, refusal, search_cap
from prospektor.sources.enrichment import Enrichment, LeadView
from prospektor.sources.errors import SourceBudgetExceeded, SourceRejected

logger = logging.getLogger(__name__)

NO_CALL_CAP = "neither the organisation nor the search sets a cap on its requests"
NO_CREDENTIAL = "its stored credential could not be opened"
REJECTED = "the provider refused the organisation's connection"


async def _no() -> bool:
    return False


class Caps(Protocol):
    """The search's and the month's request counts for one source (`storage.source_calls`)."""

    async def reserve(self, calls: int, *, search_cap: int, month_cap: int | None) -> str | None:
        """Take `calls` under both caps, or nothing. None when taken, else which cap refused."""
        ...

    async def hand_back(self, calls: int) -> None: ...


class Org(Protocol):
    """What the organisation's rows say about the source, read when a lead first needs it."""

    async def state(self) -> tuple[OrgSourceState, int]:
        """`org_sources` with its connection, and the requests already made this month."""
        ...

    async def credential(self, state: OrgSourceState) -> str:
        """The org's own credential, opened for this call. Raises when it cannot be."""
        ...

    async def rejected(self, state: OrgSourceState) -> None:
        """The provider refused the credential: the connection needs attention."""
        ...


@dataclass
class OrgEnricher:
    """`stages.customer_enrich.PlaceEnricher` over a connector. Make one per task and source."""

    connector: Any
    search: Search
    org_id: str
    available: bool  # the platform's switch (`Registry.enabled`)
    org: Org
    caps: Caps
    http: httpx.AsyncClient
    deadline: datetime
    slot: Callable[[], AbstractAsyncContextManager[None]]  # the per-connection gate
    switched_off: Callable[[], Awaitable[bool]] = _no  # an earlier task of the search already stopped it
    connection_id: str = ""
    stopped: str | None = None

    @property
    def name(self) -> str:
        return self.connector.spec.name

    async def _allowed(self) -> tuple[OrgSourceState, int, int | None] | None:
        """The org's state with the caps to hold the call to, or None with `stopped` saying why not."""
        state, month_calls = await self.org.state()
        budget = (self.search.source_budgets or {}).get(self.name)
        refused = refusal(
            self.connector.spec, state, available=self.available, named=self.name in (self.search.sources or ()),
            budget=budget, month_calls=month_calls,
        )  # fmt: skip
        if refused:
            self.stopped = REASONS[refused]
            return None
        max_calls, _ = search_cap(state, budget)
        if max_calls is None:
            # A cap in dollars cannot hold a provider that bills in its own credits.
            self.stopped = NO_CALL_CAP
            return None
        month = month_room(state, 0)
        return state, max_calls, month

    async def enrich(self, lead: LeadView) -> Enrichment | None:
        if self.stopped or await self.switched_off():
            return None
        allowed = await self._allowed()
        if allowed is None:
            return None
        state, max_calls, month_cap = allowed
        self.connection_id = state.connection_id or ""
        need = self.connector.requests_for(lead) if hasattr(self.connector, "requests_for") else 1
        refused = await self.caps.reserve(need, search_cap=max_calls, month_cap=month_cap)
        if refused:
            self.stopped = refused
            return None
        budget = Budget(self.name, max_calls=need)
        try:
            return await self._ask(lead, state, budget)
        finally:
            await self.caps.hand_back(need - budget.calls)

    async def _ask(self, lead: LeadView, state: OrgSourceState, budget: Budget) -> Enrichment | None:
        try:
            credential = await self.org.credential(state)
        except Exception as error:
            logger.error("the stored credential of %s could not be opened for %s (%s)", self.name, self.org_id, type(error).__name__)
            self.stopped = NO_CREDENTIAL
            return None
        ctx = CallContext(
            org_id=self.org_id, search_id=self.search.id, budget=budget, deadline=self.deadline, http=self.http,
            credential=credential,
        )  # fmt: skip
        try:
            async with self.slot():
                return await self.connector.enrich(lead, ctx)
        except SourceRejected:
            self.stopped = REJECTED
            await self.org.rejected(state)
            return None
        except SourceBudgetExceeded:
            return None
