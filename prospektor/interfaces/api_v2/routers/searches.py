"""Searches: estimate, submit, list, get, cancel, delete, events, leads and the CSV export."""

import logging
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor import tasks
from prospektor.core import credits
from prospektor.core.principal import Principal
from prospektor.discovery.categories import UnknownCategory
from prospektor.discovery.geocode import RegionNotFound, is_coordinates
from prospektor.interfaces.api_v2 import estimates, exports_csv, seams
from prospektor.interfaces.api_v2.deps import DbSession, Org, get_resources, get_settings, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.lead_listing import lead_filter, lead_page, sort_of
from prospektor.interfaces.api_v2.middleware.authn import sent_cookie, sent_key
from prospektor.interfaces.api_v2.pagination import (
    PageParams,
    binding_of,
    counted_page_params,
    cut,
    decode_cursor,
    encode_cursor,
    invalid_cursor,
)
from prospektor.interfaces.api_v2.policy import API_PREFIX, route_policy
from prospektor.interfaces.api_v2.presenters.searches import credits_of, progress_of, search_of
from prospektor.interfaces.api_v2.queue import SendAfterCommit
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.routers.sources import registry
from prospektor.interfaces.api_v2.schemas.leads import LeadPage
from prospektor.interfaces.api_v2.schemas.searches import CancelBody, Estimate, Search, SearchPage, SearchParams
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.interfaces.api_v2.sse import PgSearchFeed, StreamTimings, Subscribe, last_event_id, search_events, sse_response
from prospektor.interfaces.api_v2.streams import holders_of, open_streams
from prospektor.interfaces.api_v2.transactions import org_transaction
from prospektor.pipeline import models as pipeline
from prospektor.sources.enablement import REASONS, month_room, refusal
from prospektor.sources.registry import Registry
from prospektor.storage import org_sources, search_edits, search_reads, source_usage
from prospektor.storage.lead_reads import LeadFilter
from prospektor.storage.search_reads import SearchFilter
from prospektor.storage.searches import TERMINAL
from prospektor.taxonomy import resolve as taxonomy_resolve
from prospektor.taxonomy.tree import load as load_taxonomy
from prospektor.workers import dispatch
from prospektor.workers.submit import OrgDeleted, Submission, request_cancel, submit_search

logger = logging.getLogger(__name__)
router = APIRouter(tags=["searches"])

Read = Annotated[Principal, Depends(require_scope("read"))]
Write = Annotated[Principal, Depends(require_scope("write"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]
Shared = Annotated[Resources, Depends(get_resources)]
Sources = Annotated[Registry, Depends(registry)]

STATUSES = ("queued", "running", "cancelling", "done", "partial", "failed", "cancelled")
# The open source every search reads. A source on the organisation's own key is named beside it.
SOURCES = frozenset({"overture"})
_FEATURE_OF = {"icp": "scoring", "verify": "verification", "only_verified": "verification",
               "find_emails": "email_finding", "browser": "browser_crawl"}  # fmt: skip
_STAGE_FIELDS = frozenset(pipeline.Search.model_fields) - {"id"}
_KEPT_FIELDS = ("name", "categories", "sources", "source_budgets", "find_emails")


class SearchQuotas(BaseSettings):
    """An org's search quotas. Reaching `max_running_searches` is not an error: the search waits `queued`."""

    model_config = SettingsConfigDict(env_prefix="PROSPEKTOR_", extra="ignore")

    max_running_searches: int = 3
    max_queued_searches: int = 20
    searches_per_day: int = 500


def get_quotas() -> SearchQuotas:
    return SearchQuotas()


Quotas = Annotated[SearchQuotas, Depends(get_quotas)]


def customer_sources(known: Registry) -> frozenset[str]:
    """The built sources that run on an organisation's own key: a search uses one only by naming it."""
    return frozenset(name for name in known.names() if known.get(name).spec.credential.scope == "org")


def check_params(params: SearchParams, customer_sources: frozenset[str] = frozenset()) -> None:
    """What one field's type cannot say. Raises `422 validation_failed` naming the field.

    `customer_sources` are the built sources that run on an organisation's own key; whether this
    organisation may use one is `check_sources`, which needs its rows.
    """
    fields: dict[str, str] = {}
    if not params.category and not params.categories:
        fields["category"] = "send `category` or `categories`"
    if is_coordinates(params.region) and params.radius_km is None:
        fields["radius_km"] = "is required when `region` is `lat,lng`"
    if params.icp and not params.crawl:
        fields["icp"] = "needs `crawl: true`"
    unknown = sorted(set(params.sources or ()) - SOURCES - customer_sources)
    if unknown:
        fields["sources"] = f"not enabled for this organisation: {', '.join(unknown)}"
    unnamed = sorted(set(params.source_budgets or ()) - set(params.sources or ()))
    if unnamed:
        fields["source_budgets"] = f"names sources that are not in `sources`: {', '.join(unnamed)}"
    if params.list_id:
        fields["list_id"] = "adding a search's leads to a list is not available yet"
    if fields:
        raise validation_failed(fields)


async def check_sources(session: AsyncSession, org_id: str, params: SearchParams, known: Registry) -> None:
    """Refuse a search that names a source this organisation may not use now.

    The worker asks again before the first call: this only lets the caller hear at once.
    """
    for name in sorted(set(params.sources or ()) - SOURCES):
        spec = known.get(name).spec
        budget = (params.source_budgets or {}).get(name)
        state = await org_sources.state(session, org_id, name)
        # The month's count is read only for an org that set a monthly cap.
        used = await source_usage.month_calls(session, org_id, name) if month_room(state, 0) is not None else 0
        refused = refusal(
            spec, state, available=known.enabled(name), named=True,
            budget=budget.model_dump() if budget else None, month_calls=used,
        )  # fmt: skip
        if refused == "unavailable":
            raise ApiError(409, "source_unavailable", f"`{name}` is not available: {REASONS[refused]}.")
        if refused == "not_acknowledged":
            raise ApiError(403, "source_not_acknowledged", f"`{name}` cannot be used: {REASONS[refused]}.")
        if refused == "month_cap":
            raise ApiError(429, "quota_exceeded", f"`{name}` cannot be used: {REASONS[refused]}.")
        if refused == "no_cap":
            raise validation_failed({"source_budgets": f"`{name}` needs a cap: {REASONS[refused]}"})
        if refused:
            raise validation_failed({"sources": f"`{name}` cannot be used: {REASONS[refused]}"})


def check_features(params: SearchParams, settings: ApiSettings) -> None:
    """`503 feature_unavailable` for an option this deployment cannot run (`GET /meta` lists them)."""
    for field, feature in _FEATURE_OF.items():
        if getattr(params, field) and feature not in settings.features:
            raise ApiError(
                503, "feature_unavailable", f"`{field}` needs {feature}, which this deployment does not run.",
                details={"feature": feature},
            )  # fmt: skip


def unknown_category(error: UnknownCategory) -> ApiError:
    return ApiError(422, "unknown_category", str(error), details={"suggestions": error.suggestions})


def check_categories(categories: list[str] | None, text: str | None = None) -> None:
    """Canonical ids must be ids; free text must resolve, with the resolver the worker's plan uses."""
    taxonomy = load_taxonomy()
    for category in categories or []:
        if category not in taxonomy:
            try:
                suggestions = taxonomy_resolve.resolve_categories(category, taxonomy)
            except UnknownCategory as error:
                raise unknown_category(error) from None
            raise unknown_category(UnknownCategory(category, suggestions[:5]))
    if text:
        try:
            taxonomy_resolve.resolve_categories(text, taxonomy)
        except UnknownCategory as error:
            raise unknown_category(error) from None


def stage_search(params: SearchParams, org_settings: dict[str, Any]) -> pipeline.Search:
    """The request as the stages take it: the fields they know, with the organisation's defaults applied."""
    asked = params.model_dump(include=_STAGE_FIELDS)
    asked["category"] = estimates.requested_categories(params)
    if params.include_personal is None:
        asked["include_personal"] = bool(org_settings.get("include_personal_default", False))
    return pipeline.Search(**asked)


def _credit_refusal(error: credits.InsufficientCredits | credits.BudgetTooSmall) -> ApiError:
    if isinstance(error, credits.InsufficientCredits):
        details = {"balance": error.balance, "needed": error.needed}
        return ApiError(402, error.code, str(error), details=details)
    fields = {"budget": f"must be at least {error.needed}"}
    return ApiError(422, error.code, str(error), fields=fields, details={"budget": error.budget, "needed": error.needed})


def _quota(message: str, retry_after: int | None = None) -> ApiError:
    headers = {"Retry-After": str(retry_after)} if retry_after else None
    return ApiError(429, "quota_exceeded", message, headers=headers)


def _seconds_to_midnight() -> int:
    now = datetime.now(UTC)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((midnight - now).total_seconds()))


async def check_quotas(session: AsyncSession, org_id: str, quotas: SearchQuotas) -> None:
    """Called after the reservation, which holds the org's row lock: concurrent submits are counted one by one.

    Both counts include the search this transaction just inserted.
    """
    queued = (await search_reads.active_counts(session, org_id)).get("queued", 0)
    if queued > quotas.max_queued_searches:
        raise _quota(f"This organisation already has {quotas.max_queued_searches} searches waiting.")
    if await search_reads.submitted_today(session, org_id) > quotas.searches_per_day:
        raise _quota(f"The daily limit of {quotas.searches_per_day} searches is reached.", _seconds_to_midnight())


async def _quietly(what: str, search_id: str, work: Awaitable[None]) -> None:
    """After the commit nothing may fail the request: the scheduler's sweeps repair a lost message."""
    try:
        await work
    except Exception:
        logger.warning("%s for %s failed; the scheduler repairs it", what, search_id, exc_info=True)


def _stream_of(media_type: str) -> dict[str, Any]:
    """What OpenAPI shows for a streamed answer, which has no response model."""
    return {"content": {media_type: {"schema": {"type": "string"}}}}


async def _one(session: AsyncSession, org_id: str, search_id: str) -> Row:
    row = await search_reads.get(session, org_id, search_id)
    if row is None:
        raise not_found()
    return row


async def _search(session: AsyncSession, org_id: str, row: Row) -> Search:
    return search_of(row, (await search_reads.live(session, org_id, [row])).get(row.id))


@router.post("/searches/estimate", responses=error_responses("422 unknown_category", "422 region_not_found"))
@route_policy(rate_class="estimate")
async def estimate(
    params: SearchParams,
    principal: Read,
    org: Org,
    session: DbSession,
    geocoder: Annotated[seams.Geocode, Depends(seams.get_geocoder)],
    counts: Annotated[seams.PlaceCounts, Depends(seams.get_place_counts)],
    known: Sources,
) -> Estimate:
    """What a search would find and cost. Costs nothing and creates nothing."""
    check_params(params, customer_sources(known))
    try:
        return await estimates.estimate(session, org.org_id, params, geocoder, counts, known)
    except UnknownCategory as error:
        raise unknown_category(error) from None
    except RegionNotFound as error:
        raise ApiError(422, "region_not_found", str(error)) from None


@router.post(
    "/searches",
    status_code=202,
    response_model=Search,
    responses=error_responses(
        "402 insufficient_credits",
        "422 budget_too_small",
        "422 unknown_category",
        "403 email_not_verified",
        "403 source_not_acknowledged",
        "409 source_unavailable",
        "503 feature_unavailable",
        "429 quota_exceeded",
        "503 unavailable",
    ),
)
@route_policy(rate_class="search_submit", idempotent=True)
async def submit(
    request: Request,
    params: SearchParams,
    principal: Write,
    org: Org,
    resources: Shared,
    settings: Settings,
    quotas: Quotas,
    send: SendAfterCommit,
    known: Sources,
) -> JSONResponse:
    """The search row, the reservation, the plan task and the idempotency record commit together; the send follows."""
    check_params(params, customer_sources(known))
    check_features(params, settings)
    check_categories(params.categories, params.category)
    ticket = getattr(request.state, "idempotency", None)
    async with org_transaction(resources, org.org_id) as session:
        if principal.kind == "user" and settings.email_verification_required:
            if not await search_reads.email_verified(session, principal.user_id or ""):
                raise ApiError(403, "email_not_verified", "Verify your email address before starting a search.")
        if not await search_reads.lead_partition_ready(session):
            # Creating it is the scheduler's and `db upgrade`'s job; this role has no DDL rights.
            raise ApiError(503, "unavailable", "Lead storage for this month is not ready. Try again shortly.")
        await check_sources(session, org.org_id, params, known)
        asked = stage_search(params, await search_reads.org_settings(session, org.org_id))
        origin = "api" if principal.kind == "api_key" else "dashboard"
        by = Submission(
            user_id=principal.user_id,
            api_key_id=principal.key_id,
            idempotency_key=ticket.key if ticket else None,
            extra=params.model_dump(mode="json", include=set(_KEPT_FIELDS), exclude_none=True),
        )
        try:
            plan = await submit_search(session, org.org_id, asked, origin, budget=params.budget, by=by)
        except (credits.InsufficientCredits, credits.BudgetTooSmall) as error:
            raise _credit_refusal(error) from None
        except OrgDeleted:
            raise ApiError(403, "no_active_org", "This organisation was deleted.") from None
        await check_quotas(session, org.org_id, quotas)
        body = (await _search(session, org.org_id, await _one(session, org.org_id, plan.search_id))).model_dump(mode="json")
        if ticket is not None:
            await ticket.complete(session, 202, body)
    # Queued here, sent once the response is on its way: the transaction above has committed by then.
    message = tasks.TaskMessage(org_id=plan.org_id, search_id=plan.search_id, lead_id=plan.lead_id, stage=plan.stage)
    send(plan.queue, dispatch.task_name_for(plan.stage), message)
    return JSONResponse(body, status_code=202, headers={"Location": f"{API_PREFIX}/searches/{plan.search_id}"})


def _statuses(text: str | None) -> tuple[str, ...]:
    wanted = tuple(part.strip() for part in (text or "").split(",") if part.strip())
    unknown = sorted(set(wanted) - set(STATUSES))
    if unknown:
        raise validation_failed({"status": f"unknown values {unknown}; known: {list(STATUSES)}"})
    return wanted


@router.get("/searches")
async def list_searches(
    principal: Read,
    org: Org,
    session: DbSession,
    settings: Settings,
    status: str | None = None,
    created_by: str | None = None,
    q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
    include_total: bool = False,
) -> SearchPage:
    """Newest first."""
    wanted = SearchFilter(statuses=_statuses(status), created_by=created_by, q=q)
    binding = binding_of(list="searches", filter=wanted.model_dump(mode="json"))
    before = None
    if cursor:
        position = decode_cursor(settings.secret_bytes, cursor, binding)
        try:
            before = (datetime.fromisoformat(position["at"]), str(position["id"]))
        except (KeyError, TypeError, ValueError):
            raise invalid_cursor() from None
    rows, more = cut(await search_reads.page(session, org.org_id, wanted, before=before, limit=limit + 1), limit)
    live = await search_reads.live(session, org.org_id, rows)
    last = {"at": rows[-1].created_at.isoformat(), "id": rows[-1].id} if more else None
    return SearchPage(
        data=[search_of(row, live.get(row.id)) for row in rows],
        next_cursor=encode_cursor(settings.secret_bytes, last, binding) if last else None,
        total=await search_reads.count(session, org.org_id, wanted) if include_total else None,
    )


@router.get("/searches/{search_id}", responses=error_responses("404 not_found"))
async def get_search(search_id: str, principal: Read, org: Org, session: DbSession) -> Search:
    return await _search(session, org.org_id, await _one(session, org.org_id, search_id))


@router.post("/searches/{search_id}/cancel", status_code=202, responses=error_responses("409 search_not_cancellable"))
async def cancel(
    search_id: str,
    principal: Write,
    org: Org,
    resources: Shared,
    announce: Annotated[seams.Announce, Depends(seams.get_announce)],
    body: CancelBody | None = None,
) -> Search:
    """A queued search ends `cancelled` here; a running one becomes `cancelling` and its tasks are told."""
    keep = body.keep_results if body else True
    async with org_transaction(resources, org.org_id) as session:
        await _one(session, org.org_id, search_id)
        asked = await request_cancel(session, org.org_id, search_id, keep_results=keep)
        if asked.was is None:
            raise ApiError(409, "search_not_cancellable", "The search has already ended or is being cancelled.")
        search = await _search(session, org.org_id, await _one(session, org.org_id, search_id))
    await _quietly("The cancel announcement", search_id, announce(org.org_id, search_id, asked))
    return search


@router.delete("/searches/{search_id}", status_code=204, responses=error_responses("409 conflict"))
async def delete_search(search_id: str, principal: Write, org: Org, session: DbSession) -> Response:
    """The search with its events and leads. Nothing is refunded."""
    outcome = await search_edits.delete(session, org.org_id, search_id)
    if outcome is None:
        raise not_found()
    if outcome == "active":
        raise ApiError(409, "conflict", "The search is still active. Cancel it first.")
    return Response(status_code=204)


def _still_valid(request: Request, resources: Resources, principal: Principal):
    """Re-check the credential the stream was opened with: revoked, expired or moved to another org closes it."""
    key = sent_key(request.headers.get("authorization"), request.headers.get("x-api-key"))
    cookie = sent_cookie(request.headers.get("cookie"), resources.settings.session_cookie_name)

    async def allowed() -> bool:
        authenticator = resources.authenticator
        current = await authenticator.api_key(key) if key else await authenticator.session(cookie) if cookie else None
        return current is not None and current.org_id == principal.org_id

    return allowed


def _feed(request: Request, resources: Resources, principal: Principal, org_id: str, search_id: str) -> PgSearchFeed:
    async def loaded() -> tuple[Row, search_reads.Live | None] | None:
        async with org_transaction(resources, org_id) as session:
            row = await search_reads.get(session, org_id, search_id)
            if row is None:
                return None
            return row, (await search_reads.live(session, org_id, [row])).get(search_id)

    async def final() -> dict[str, Any] | None:
        found = await loaded()
        return search_of(*found).model_dump(mode="json") if found else None

    async def progress() -> dict[str, Any] | None:
        found = await loaded()
        if found is None:
            return None
        held = credits_of(found[0])
        return progress_of(*found).model_dump(mode="json") | {"credits": {"reserved": held.reserved, "claimed": held.claimed}}

    return PgSearchFeed(
        resources.sessions, org_id, search_id,
        final=final, progress=progress, allowed=_still_valid(request, resources, principal),
    )  # fmt: skip


@router.get(
    "/searches/{search_id}/events",
    response_class=StreamingResponse,
    responses={200: _stream_of("text/event-stream"), **error_responses("404 not_found")},
)
@route_policy(streaming=True)
async def events(
    request: Request,
    search_id: str,
    principal: Read,
    org: Org,
    session: DbSession,
    resources: Shared,
    subscribe: Annotated[Subscribe, Depends(seams.get_subscribe)],
    timings: Annotated[StreamTimings, Depends(seams.get_stream_timings)],
    after: Annotated[int | None, Query(ge=0)] = None,
    last_event: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Stored events after `after` (or `Last-Event-ID`), then live, then `end`."""
    await _one(session, org.org_id, search_id)
    streams = open_streams(request.app, resources.settings.sse_max_streams)
    holders = holders_of(principal)
    streams.take(holders)
    feed = _feed(request, resources, principal, org.org_id, search_id)

    async def frames() -> AsyncIterator[str]:
        try:
            async for line in search_events(feed, subscribe, search_id, last_event_id(last_event, after), timings):
                yield line
        finally:
            streams.give_back(holders)

    return sse_response(frames())


def _not_ready(row: Row) -> ApiError:
    return ApiError(409, "search_not_ready", "The search has not stored leads yet.", details={"status": row.status})


@router.get("/searches/{search_id}/leads", responses=error_responses("409 search_not_ready", "404 not_found"))
async def search_leads(
    search_id: str,
    principal: Read,
    org: Org,
    session: DbSession,
    settings: Settings,
    wanted: Annotated[LeadFilter, Depends(lead_filter)],
    params: Annotated[PageParams, Depends(counted_page_params)],
    sort: str | None = None,
) -> LeadPage:
    """Readable as soon as discovery has stored leads; `complete` turns true when the search ends."""
    row = await _one(session, org.org_id, search_id)
    ended = row.status in TERMINAL
    if not ended and row.found_count is None:
        raise _not_ready(row)
    wanted = wanted.model_copy(update={"search_id": search_id})
    return await lead_page(
        session, org.org_id, settings.secret_bytes, wanted, sort_of(sort, row), params, search=row, complete=ended
    )


@router.get(
    "/searches/{search_id}/export.csv",
    response_class=StreamingResponse,
    responses={200: _stream_of("text/csv"), **error_responses("409 search_not_ready", "422 export_too_large")},
)
@route_policy(rate_class="export", streaming=True)
async def export_csv(
    search_id: str,
    principal: Read,
    org: Org,
    session: DbSession,
    resources: Shared,
    settings: Settings,
    wanted: Annotated[LeadFilter, Depends(lead_filter)],
) -> StreamingResponse:
    """The search's leads as CSV, streamed. Only for an ended search of at most `export_sync_rows` leads."""
    row = await _one(session, org.org_id, search_id)
    if row.status not in TERMINAL:
        raise _not_ready(row)
    wanted = wanted.model_copy(update={"search_id": search_id})
    if await exports_csv.matching(session, org.org_id, wanted, row) > settings.export_sync_rows:
        raise ApiError(
            422, "export_too_large", f"More than {settings.export_sync_rows} rows: use `POST /exports`.",
            details={"limit": settings.export_sync_rows},
        )  # fmt: skip
    lines = exports_csv.lines(resources, org.org_id, wanted, sort_of(None, row), row)
    headers = {"Content-Disposition": f'attachment; filename="prospektor-{search_id}.csv"'}
    return StreamingResponse(lines, media_type="text/csv; charset=utf-8", headers=headers)
