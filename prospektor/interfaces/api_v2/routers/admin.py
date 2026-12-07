"""Platform administration: every user and organisation, for the deployment's admins.

Each route depends on `platform_admin`, which answers anyone else `404`. Account tables carry no tenant
policy, so they are read with no organisation set; a tenant table (`credit_ledger`, `searches`) is
touched only in a transaction scoped to the one organisation being acted on.
"""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import credits
from prospektor.core.audit import audit
from prospektor.core.identity import platform, sessions, tokens, users
from prospektor.db.engine import set_org
from prospektor.interfaces.api_v2.errors import ApiError, error_responses, not_found, validation_failed
from prospektor.interfaces.api_v2.pagination import (
    PageParams,
    binding_of,
    cut,
    decode_cursor,
    encode_cursor,
    invalid_cursor,
    page_params,
)
from prospektor.interfaces.api_v2.platform_admin import Operator, PlatformAdmin
from prospektor.interfaces.api_v2.presenters.admin import admin_org, admin_user
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.routers._identity import Accounts, IdentityRoute, Shared, transaction
from prospektor.interfaces.api_v2.schemas.admin import (
    AdminOrg,
    AdminOrgPage,
    AdminUser,
    AdminUserPage,
    GrantBody,
    ResetLink,
)
from prospektor.interfaces.api_v2.transactions import org_transaction

router = APIRouter(
    prefix="/admin", tags=["admin"], route_class=IdentityRoute, responses=error_responses("404 not_found")
)

Paging = Annotated[PageParams, Depends(page_params)]
Contains = Annotated[str | None, Query(max_length=254)]


def _after(secret: bytes, cursor: str | None, binding: str) -> platform.Position | None:
    if not cursor:
        return None
    position = decode_cursor(secret, cursor, binding)
    try:
        return datetime.fromisoformat(position["at"]), str(position["id"])
    except (KeyError, TypeError, ValueError):
        raise invalid_cursor() from None


def _next(secret: bytes, rows: list[Row[Any]], more: bool, binding: str) -> str | None:
    if not more:
        return None
    return encode_cursor(secret, {"at": rows[-1].created_at.isoformat(), "id": rows[-1].id}, binding)


@router.get("/users")
async def admin_list_users(admin: PlatformAdmin, resources: Shared, paging: Paging, q: Contains = None) -> AdminUserPage:
    """Every user, newest first, with the organisations each belongs to. `q` is part of an email."""
    secret, binding = resources.settings.secret_bytes, binding_of(list="admin_users", q=q)
    after = _after(secret, paging.cursor, binding)
    async with transaction(resources) as db:
        rows, more = cut(await platform.users_page(db, q=q, after=after, limit=paging.limit + 1), paging.limit)
        held = await platform.memberships_of(db, [row.id for row in rows])
    data = [admin_user(row, held[row.id]) for row in rows]
    return AdminUserPage(data=data, next_cursor=_next(secret, rows, more, binding))


async def _search_counts(resources: Resources, org_ids: list[str]) -> dict[str, int]:
    """One connection, scoped to each organisation in turn: row-level security shows one org at a time."""
    counts: dict[str, int] = {}
    async with transaction(resources) as db:
        for org_id in org_ids:
            await set_org(db, org_id)
            counts[org_id] = await platform.search_count(db, org_id)
    return counts


@router.get("/orgs")
async def admin_list_orgs(admin: PlatformAdmin, resources: Shared, paging: Paging, q: Contains = None) -> AdminOrgPage:
    """Every live organisation, newest first. `q` is part of a name, or a whole organisation id."""
    secret, binding = resources.settings.secret_bytes, binding_of(list="admin_orgs", q=q)
    after = _after(secret, paging.cursor, binding)
    async with transaction(resources) as db:
        rows, more = cut(await platform.orgs_page(db, q=q, after=after, limit=paging.limit + 1), paging.limit)
    searches = await _search_counts(resources, [row.id for row in rows])
    data = [admin_org(row, searches[row.id]) for row in rows]
    return AdminOrgPage(data=data, next_cursor=_next(secret, rows, more, binding))


async def _user(db: AsyncSession, user_id: str) -> Row[Any]:
    row = await platform.user(db, user_id)
    if row is None:
        raise not_found()
    return row


async def _shown(db: AsyncSession, user_id: str) -> AdminUser:
    return admin_user(await _user(db, user_id), (await platform.memberships_of(db, [user_id]))[user_id])


@router.post("/users/{user_id}/disable", responses=error_responses("409 conflict"))
async def admin_disable_user(user_id: str, actor: Operator, resources: Shared) -> AdminUser:
    """Block sign-in and end the user's sessions. Takes effect on their next request."""
    if user_id == actor.actor_id:
        raise ApiError(409, "conflict", "You cannot disable your own account.")
    async with transaction(resources) as db:
        await _user(db, user_id)
        changed = await users.disable(db, user_id)
        ended = await sessions.revoke_all(db, user_id, sessions.ADMIN)
        if changed:
            meta = {"sessions_ended": ended}
            await audit(db, actor, "user.disabled", target_type="user", target_id=user_id, meta=meta)
        return await _shown(db, user_id)


@router.post("/users/{user_id}/enable")
async def admin_enable_user(user_id: str, actor: Operator, resources: Shared) -> AdminUser:
    async with transaction(resources) as db:
        await _user(db, user_id)
        if await users.enable(db, user_id):
            await audit(db, actor, "user.enabled", target_type="user", target_id=user_id)
        return await _shown(db, user_id)


@router.post("/users/{user_id}/reset-link", responses=error_responses("409 conflict"))
async def admin_reset_link(
    user_id: str, actor: Operator, resources: Shared, identity: Accounts, response: Response
) -> ResetLink:
    """A one-time password-reset link, valid one hour, to pass on over a trusted channel. It replaces older ones."""
    async with transaction(resources) as db:
        found = await _user(db, user_id)
    if found.disabled:
        raise ApiError(409, "conflict", "This user is disabled. Enable the account before resetting its password.")
    url = await identity.reset_link(found.email, actor)
    if url is None:
        raise not_found()
    response.headers["Cache-Control"] = "no-store"
    return ResetLink(url=url, expires_at=datetime.now(UTC) + tokens.RESET_TTL)


@router.post("/orgs/{org_id}/credits")
async def admin_grant_credits(org_id: str, body: GrantBody, actor: Operator, resources: Shared) -> AdminOrg:
    """Add credits to an organisation's ledger, as `operator`, with the reason recorded on the entry."""
    most = resources.settings.platform_admin_max_grant
    if body.amount > most:
        raise validation_failed({"amount": f"must be at most {most} in one grant"})
    async with org_transaction(resources, org_id) as db:
        try:
            await credits.grant(
                db, org_id, body.amount, reason=body.reason, actor_type="operator", actor_id=actor.actor_id
            )
        except credits.UnknownOrg:
            raise not_found() from None
        # Read under the lock the grant took. A deleted organisation is refused, and the grant rolls back.
        row = await platform.org(db, org_id)
        if row is None:
            raise not_found()
        granted = replace(actor, org_id=org_id)
        await audit(db, granted, "credits.granted", target_type="org", target_id=org_id, meta={"amount": body.amount})
        return admin_org(row, await platform.search_count(db, org_id))
