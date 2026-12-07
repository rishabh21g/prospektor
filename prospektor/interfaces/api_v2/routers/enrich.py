"""Single-record enrichment: one business in, one flat object out. What a Clay HTTP API column calls.

`api` never crawls: a site not in `site_cache` is handed to `worker-crawl` as `crawl.site`, and the
request waits for its signal for a bounded time, then answers `202`. The answer comes from the site
alone: the places lake is not read, and `verify` and `find_emails` are refused.
"""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from prospektor import tasks
from prospektor.core import credits
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2 import enrichment
from prospektor.interfaces.api_v2.deps import Org, get_resources, get_settings, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, unavailable, validation_failed
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.schemas.enrich import EnrichPending, EnrichRequest, EnrichResult
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.interfaces.api_v2.transactions import org_transaction
from prospektor.storage import caches
from prospektor.storage import suppression_store as suppression
from prospektor.tasks import SiteCrawlMessage

logger = logging.getLogger(__name__)
router = APIRouter(tags=["enrich"])

Enricher = Annotated[Principal, Depends(require_scope("enrich"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]
Shared = Annotated[Resources, Depends(get_resources)]

QUEUE, TASK = "crawl", "crawl.site"
RESULT_KEY = "pk:enrich:res:{request_id}"  # written by `worker-crawl`
POLL_S = 0.25
RETRY_AFTER_S = 5
# Not built on this endpoint yet: the option, and the feature its refusal names.
_NOT_BUILT = {"verify": "verification", "find_emails": "email_finding"}
_ERRORS = error_responses("402 insufficient_credits", "422 validation_failed", "503 feature_unavailable")
_RESPONSES: dict[int | str, dict[str, Any]] = {202: {"model": EnrichPending, "description": "The crawl is still running"}, **_ERRORS}


class Signals(Protocol):
    async def get(self, key: str) -> str | None: ...


def _signals(request: Request) -> Signals | None:
    """Where `worker-crawl` says a crawl ended: Redis. Tests put their own on `app.state.enrich_signals`."""
    return getattr(request.app.state, "enrich_signals", None) or get_resources(request).redis


def _refuse_unbuilt(asked: EnrichRequest) -> None:
    for option, feature in _NOT_BUILT.items():
        if getattr(asked, option):
            raise ApiError(503, "feature_unavailable", f"`{option}` is not available on this endpoint yet.", details={"feature": feature})


def _short(balance: int, cost: int) -> ApiError:
    message = f"Not enough credits: a lookup costs {cost} and the balance is {balance}."
    return ApiError(402, "insufficient_credits", message, details={"balance": balance, "needed": cost})


async def _answer(
    shared: Resources, org_id: str, principal: Principal, domain: str, asked: EnrichRequest, cost: int, *, cached: bool, check_balance: bool
) -> EnrichResult | None:
    """The answer from `site_cache`, charged, in one short transaction. None when the site is not cached.

    A suppressed site answers `not_found` like any site that cannot be read: the list is not revealed."""
    now = datetime.now(UTC)
    async with org_transaction(shared, org_id) as session:
        if check_balance and (held := await credits.balance(session, org_id)).balance < cost:
            raise _short(held.balance, cost)
        home = f"https://{domain}/"
        if (await suppression.matching(session, org_id, sites=[home])).blocks_site(home):
            return enrichment.not_found(domain)
        row = await caches.site_of_domain(session, domain, since=now - timedelta(days=asked.max_age_days), now=now)
        if row is None:
            return None
        listed = await suppression.matching(session, org_id, emails=[str(found.get("value") or "") for found in row.emails or ()])
        try:
            charged = await credits.charge_enrich(
                session, org_id, domain, cost=cost, day=now.date(),
                actor_type="api_key" if principal.kind == "api_key" else "user", actor_id=principal.actor_id,
            )  # fmt: skip
        except credits.InsufficientCredits as short:
            # A concurrent request spent the credits: the result is discarded.
            raise _short(short.balance, cost) from None
        await credits.record_usage(session, org_id, {"enrich_calls": 1}, api_key_id=principal.key_id or "", day=now.date())
        await credits.record_usage(session, org_id, {"credits_spent": charged}, day=now.date())
        return enrichment.result_of(
            row, domain, asked, keep_email=lambda email: not listed.blocks_email(email), cached=cached, credits_charged=charged
        )


async def _crawled(signals: Signals, key: str, budget_s: float) -> str | None:
    """How the crawl ended, or None when the time budget ran out first."""
    deadline = time.monotonic() + budget_s
    while True:
        if (said := await signals.get(key)) is not None:
            try:
                return str(json.loads(said).get("status"))
            except (ValueError, AttributeError):
                return "error"
        if time.monotonic() + POLL_S > deadline:
            return None
        await asyncio.sleep(POLL_S)


def _pending() -> JSONResponse:
    body = EnrichPending(retry_after=RETRY_AFTER_S).model_dump()
    return JSONResponse(body, status_code=202, headers={"Retry-After": str(RETRY_AFTER_S), "Cache-Control": "no-store"})


async def _lookup(
    asked: EnrichRequest, request: Request, org_id: str, principal: Principal, shared: Resources, settings: ApiSettings
) -> EnrichResult | JSONResponse:
    try:
        domain = enrichment.site_of(asked)
    except enrichment.NoSite as refused:
        raise validation_failed({refused.field: str(refused)}) from None
    _refuse_unbuilt(asked)
    cost = credits.load_costs().per_enrich
    found = await _answer(shared, org_id, principal, domain, asked, cost, cached=True, check_balance=True)
    if found is not None:
        return found
    signals = _signals(request)
    if signals is None:
        raise unavailable("Lookups of sites not seen before are unavailable just now. Try again shortly.")
    key = RESULT_KEY.format(request_id=enrichment.request_id(domain))
    # A signal already there is a crawl of the last two minutes that left no row: it failed, or is not done.
    ended = await signals.get(key)
    if ended is None:
        enqueue = getattr(request.app.state, "enqueue", tasks.enqueue)
        await enqueue(QUEUE, TASK, SiteCrawlMessage(org_id=org_id, domain=domain, reason="enrich", request_id=enrichment.request_id(domain)))
    status = await _crawled(signals, key, settings.enrich_sync_seconds)
    if status is None or status == "busy":
        return _pending()
    if status == "error":
        return enrichment.not_found(domain)
    return await _answer(shared, org_id, principal, domain, asked, cost, cached=False, check_balance=False) or _pending()


@router.post("/enrich/company", responses=_RESPONSES)
@route_policy(rate_class="enrich")
async def enrich_company(
    body: EnrichRequest, request: Request, org: Org, principal: Enricher, shared: Shared, settings: Settings
) -> EnrichResult:
    """Contacts of one business by its domain. Charged at most once a UTC day for a domain; safe to repeat."""
    return await _lookup(body, request, org.org_id, principal, shared, settings)  # type: ignore[return-value]


@router.get("/enrich/company", responses=_RESPONSES)
@route_policy(rate_class="enrich")
async def enrich_company_by_query(
    asked: Annotated[EnrichRequest, Query()], request: Request, org: Org, principal: Enricher, shared: Shared, settings: Settings
) -> EnrichResult:
    """The same lookup with its fields as query parameters, for a tool that can only send a GET."""
    return await _lookup(asked, request, org.org_id, principal, shared, settings)  # type: ignore[return-value]
