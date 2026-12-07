"""`GET /me`, `PATCH /account`, `DELETE /account`."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import credits
from prospektor.core.identity import actions, orgs, users
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2 import seams
from prospektor.interfaces.api_v2.cookies import clear_session
from prospektor.interfaces.api_v2.deps import DbSession, Org, require_scope, require_session
from prospektor.interfaces.api_v2.errors import error_responses
from prospektor.interfaces.api_v2.org_searches import Cancelled, announce_cancelled, cancel_open
from prospektor.interfaces.api_v2.routers._identity import Accounts, Caller, IdentityRoute, Shared
from prospektor.interfaces.api_v2.schemas.auth import AccountPatch, Costs, Me, MeActor, PasswordBody, User

router = APIRouter(tags=["account"], route_class=IdentityRoute)

SignedInUser = Annotated[Principal, Depends(require_session())]


@router.get("/me", response_model_exclude_none=True)
async def me(principal: Annotated[Principal, Depends(require_scope("read"))], org: Org, db: DbSession) -> Me:
    """The v1 endpoint kept for key holders: the org, its balance and what things cost."""
    found = await orgs.get(db, org.org_id)
    held = await credits.balance(db, org.org_id)
    by_key = principal.kind == "api_key"
    actor = MeActor(
        type=principal.kind,
        id=principal.actor_id,
        role=None if by_key else principal.role,
        scopes=sorted(principal.scopes) if by_key else None,
    )
    costs = Costs(**credits.load_costs().model_dump())
    return Me(org_id=found.id, org_name=found.name, balance=held.balance, reserved=held.reserved, costs=costs, actor=actor)


@router.patch("/account")
async def update_account(body: AccountPatch, principal: SignedInUser, db: DbSession) -> User:
    if body.name is None:
        return User(**(await users.get(db, principal.user_id or "")).model_dump())
    return User(**(await actions.rename_user(db, principal, body.name)).model_dump())


@router.delete("/account", status_code=204, responses=error_responses("401 invalid_credentials", "409 last_owner"))
async def delete_account(
    body: PasswordBody,
    principal: SignedInUser,
    identity: Accounts,
    client: Caller,
    resources: Shared,
    announce: Annotated[seams.Announce, Depends(seams.get_announce)],
) -> Response:
    """An org the user was alone in goes with them, its open searches cancelled as `DELETE /org` does."""
    cancelled: list[Cancelled] = []

    async def cancel_searches(db: AsyncSession, org_id: str) -> None:
        cancelled.extend(await cancel_open(db, org_id))

    await identity.delete_account(principal, body.current_password, client, on_org_deleted=cancel_searches)
    await announce_cancelled(announce, cancelled)
    response = Response(status_code=204)
    clear_session(response, resources.settings)
    return response
