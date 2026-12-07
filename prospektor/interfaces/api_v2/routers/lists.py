"""Lists: saved, named collections of leads. The leads of a list are read with `GET /leads?list_id=`."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import Row

from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import DbSession, Org, get_settings, require_scope
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found
from prospektor.interfaces.api_v2.pagination import (
    Page,
    PageParams,
    binding_of,
    cut,
    decode_cursor,
    encode_cursor,
    invalid_cursor,
    page_params,
)
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.schemas.lists import Changed, LeadList, ListCreate, ListUpdate, Members
from prospektor.interfaces.api_v2.settings import ApiSettings
from prospektor.storage import lists as store

router = APIRouter(prefix="/lists", tags=["lists"])

Reader = Annotated[Principal, Depends(require_scope("read"))]
Writer = Annotated[Principal, Depends(require_scope("write"))]
Settings = Annotated[ApiSettings, Depends(get_settings)]


def _shape(row: Row) -> LeadList:
    return LeadList(
        id=row.id,
        name=row.name,
        description=row.description or "",
        lead_count=row.lead_count,
        created_by=row.created_by_user_id,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _name_taken() -> ApiError:
    return ApiError(409, "conflict", "A list with this name already exists.", fields={"name": "is already in use"})


def _too_large(limit: int) -> ApiError:
    return ApiError(
        422, "selection_too_large", f"A selection may name at most {limit} leads.", details={"max": limit}
    )


def _after(settings: ApiSettings, cursor: str | None, binding: str) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    position = decode_cursor(settings.secret_bytes, cursor, binding)
    try:
        return datetime.fromisoformat(position["updated_at"]), str(position["id"])
    except (KeyError, TypeError, ValueError):
        raise invalid_cursor() from None


@router.get("")
async def list_lists(
    session: DbSession,
    org: Org,
    principal: Reader,
    settings: Settings,
    paging: Annotated[PageParams, Depends(page_params)],
    q: Annotated[str | None, Query(max_length=120)] = None,
) -> Page[LeadList]:
    """Most recently changed first."""
    binding = binding_of(q=q)
    rows = await store.page(
        session, org.org_id, q=q, after=_after(settings, paging.cursor, binding), limit=paging.limit + 1
    )
    rows, more = cut(rows, paging.limit)
    position = {"updated_at": rows[-1].updated_at.isoformat(), "id": rows[-1].id} if more else None
    return Page[LeadList](
        data=[_shape(row) for row in rows],
        next_cursor=encode_cursor(settings.secret_bytes, position, binding) if position else None,
    )


@router.post("", status_code=201, responses=error_responses("409 conflict"))
@route_policy(idempotent=True)
async def create_list(body: ListCreate, session: DbSession, org: Org, principal: Writer) -> LeadList:
    try:
        row = await store.create(
            session, org.org_id, name=body.name, description=body.description, user_id=principal.user_id
        )
    except store.NameTaken:
        raise _name_taken() from None
    return _shape(row)


@router.get("/{list_id}", responses=error_responses("404 not_found"))
async def get_list(list_id: str, session: DbSession, org: Org, principal: Reader) -> LeadList:
    row = await store.get(session, org.org_id, list_id)
    if row is None:
        raise not_found()
    return _shape(row)


@router.patch("/{list_id}", responses=error_responses("409 conflict"))
async def update_list(list_id: str, body: ListUpdate, session: DbSession, org: Org, principal: Writer) -> LeadList:
    try:
        row = await store.rename(session, org.org_id, list_id, name=body.name, description=body.description)
    except store.NameTaken:
        raise _name_taken() from None
    if row is None:
        raise not_found()
    return _shape(row)


@router.delete("/{list_id}", status_code=204, responses=error_responses("404 not_found"))
async def delete_list(list_id: str, session: DbSession, org: Org, principal: Writer) -> Response:
    """The leads themselves stay."""
    if not await store.delete(session, org.org_id, list_id):
        raise not_found()
    return Response(status_code=204)


@router.post("/{list_id}/leads", responses=error_responses("404 not_found", "422 selection_too_large"))
@route_policy(rate_class="bulk")
async def add_leads(
    list_id: str, body: Members, session: DbSession, org: Org, principal: Writer, settings: Settings
) -> Changed:
    """Adding a lead twice is a no-op, so `affected` counts only the new members."""
    try:
        changed = await store.add_leads(
            session, org.org_id, list_id, body.selection, user_id=principal.user_id, limit=settings.bulk_selection_max
        )
    except store.TooManySelected as refused:
        raise _too_large(refused.limit) from None
    if changed is None:
        raise not_found()
    return Changed(matched=changed.matched, affected=changed.affected)


@router.post("/{list_id}/leads/remove", responses=error_responses("404 not_found", "422 selection_too_large"))
@route_policy(rate_class="bulk")
async def remove_leads(
    list_id: str, body: Members, session: DbSession, org: Org, principal: Writer, settings: Settings
) -> Changed:
    try:
        changed = await store.remove_leads(
            session, org.org_id, list_id, body.selection, limit=settings.bulk_selection_max
        )
    except store.TooManySelected as refused:
        raise _too_large(refused.limit) from None
    if changed is None:
        raise not_found()
    return Changed(matched=changed.matched, affected=changed.affected)
