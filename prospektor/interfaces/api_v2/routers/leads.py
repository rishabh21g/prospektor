"""Leads across searches: list, get, delete and the bulk actions."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import DbSession, Org, get_settings, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.lead_listing import check_filter, lead_filter, lead_page, shape, sort_of
from prospektor.interfaces.api_v2.pagination import PageParams, counted_page_params
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.schemas.leads import (
    Activity,
    BulkAction,
    BulkResult,
    LeadDetail,
    LeadPage,
    LeadSelection,
    ListRef,
    SearchRef,
)
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage import lead_edits, lead_reads, search_reads
from prospektor.storage.lead_reads import LeadFilter

router = APIRouter(tags=["leads"])

Read = Annotated[Principal, Depends(require_scope("read"))]
Write = Annotated[Principal, Depends(require_scope("write"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]


@router.get("/leads")
async def list_leads(
    principal: Read,
    org: Org,
    session: DbSession,
    settings: Settings,
    wanted: Annotated[LeadFilter, Depends(lead_filter)],
    params: Annotated[PageParams, Depends(counted_page_params)],
    sort: str | None = None,
) -> LeadPage:
    """The org's leads across searches. With `search_id` the query is pruned to that search's partition."""
    search = await search_reads.get(session, org.org_id, wanted.search_id) if wanted.search_id else None
    return await lead_page(session, org.org_id, settings.secret_bytes, wanted, sort_of(sort, search), params, search=search)


@router.get("/leads/{lead_id}", responses=error_responses("404 not_found"))
async def get_lead(lead_id: str, principal: Read, org: Org, session: DbSession) -> LeadDetail:
    row = await lead_reads.get(session, org.org_id, lead_id)
    shaped = await shape(session, org.org_id, [row]) if row is not None else []
    if row is None or not shaped:
        # A lead whose own site is suppressed reads as absent.
        raise not_found()
    activity = Activity(
        searches=[
            SearchRef(id=found.id, name=found.name, created_at=found.created_at)
            for found in await lead_reads.other_searches(session, org.org_id, row)
        ],
        lists=[ListRef(id=found.id, name=found.name) for found in await lead_reads.lists_of(session, org.org_id, lead_id)],
    )
    return LeadDetail(**shaped[0].model_dump(), activity=activity)


@router.delete("/leads/{lead_id}", status_code=204, responses=error_responses("404 not_found"))
async def delete_lead(lead_id: str, principal: Write, org: Org, session: DbSession) -> Response:
    if not await lead_edits.delete(session, org.org_id, [lead_id]):
        raise not_found()
    return Response(status_code=204)


async def selected_ids(
    session: AsyncSession, org_id: str, selection: LeadSelection, maximum: int
) -> list[str]:
    """The leads a selection names in this org. Raises `422 selection_too_large` past `maximum`."""
    if selection.filter is not None:
        check_filter(selection.filter)
    if selection.ids is not None and len(selection.ids) > maximum:
        raise too_large(maximum)
    found = await lead_reads.matching_ids(
        session, org_id, selection.filter, only=selection.ids, exclude=selection.exclude_ids or (), limit=maximum + 1
    )
    if len(found) > maximum:
        raise too_large(maximum)
    return found


def too_large(maximum: int) -> ApiError:
    return ApiError(
        422, "selection_too_large", f"The selection matches more than {maximum} leads.", details={"limit": maximum}
    )


@router.post("/leads/bulk", responses=error_responses("422 selection_too_large", "404 not_found"))
@route_policy(rate_class="bulk", idempotent=True)
async def bulk(action: BulkAction, principal: Write, org: Org, session: DbSession, settings: Settings) -> BulkResult:
    """`add_to_list`, `remove_from_list`, `delete` or `suppress`, for the ids or the filter sent."""
    in_list = action.action in ("add_to_list", "remove_from_list")
    if in_list and not action.list_id:
        raise validation_failed({"list_id": "is required for this action"})
    if in_list and not await lead_edits.lock_list(session, org.org_id, action.list_id or ""):
        raise not_found("No such list.")
    lead_ids = await selected_ids(session, org.org_id, action.selection, settings.bulk_selection_max)
    if action.action == "add_to_list":
        affected = await lead_edits.add_to_list(session, org.org_id, action.list_id or "", lead_ids, principal.user_id)
    elif action.action == "remove_from_list":
        affected = await lead_edits.remove_from_list(session, org.org_id, action.list_id or "", lead_ids)
    elif action.action == "delete":
        affected = await lead_edits.delete(session, org.org_id, lead_ids)
    else:
        affected = await lead_edits.suppress(
            session, org.org_id, lead_ids, reason=action.reason, user_id=principal.user_id
        )
    return BulkResult(matched=len(lead_ids), affected=affected)
