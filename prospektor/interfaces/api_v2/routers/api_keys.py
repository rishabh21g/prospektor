"""`/api-keys`. Session only: a key can never manage keys."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from prospektor.core.identity import actions, api_keys
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2.deps import AuditActor, DbSession, Org, require_role
from prospektor.interfaces.api_v2.errors import error_responses
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.routers._identity import Accounts, IdentityRoute, Shared, transaction
from prospektor.interfaces.api_v2.schemas.api_keys import ApiKey, ApiKeyCreate, ApiKeyCreated, ApiKeyList, ApiKeyPatch

router = APIRouter(prefix="/api-keys", tags=["api-keys"], route_class=IdentityRoute)

Admin = Annotated[Principal, Depends(require_role("admin"))]


@router.get("")
async def list_keys(principal: Admin, org: Org, db: DbSession, include_revoked: bool = False) -> ApiKeyList:
    keys = await api_keys.listing(db, org.org_id, include_revoked=include_revoked)
    return ApiKeyList(data=[ApiKey(**key.model_dump()) for key in keys])


@router.post(
    "",
    status_code=201,
    responses=error_responses("403 email_not_verified", "422 validation_failed", "401 invalid_credentials"),
)
@route_policy(idempotent=True)
async def create_key(
    body: ApiKeyCreate, principal: Admin, org: Org, identity: Accounts, resources: Shared, actor: AuditActor
) -> ApiKeyCreated:
    """The secret is in this response and nowhere afterwards: only its hash is stored."""
    await identity.confirm_password(principal, body.current_password)
    async with transaction(resources, org.org_id) as db:
        key, secret = await actions.create_key(
            db,
            principal,
            actor,
            label=body.label,
            scopes=list(body.scopes),
            expires_at=body.expires_at,
            verification_required=identity.deployment.verification_required,
        )
    return ApiKeyCreated(**key.model_dump(), secret=secret)


@router.patch("/{key_id}", responses=error_responses("404 not_found"))
async def relabel_key(key_id: str, body: ApiKeyPatch, principal: Admin, org: Org, db: DbSession) -> ApiKey:
    return ApiKey(**(await api_keys.relabel(db, org.org_id, key_id, body.label)).model_dump())


@router.delete("/{key_id}", status_code=204, responses=error_responses("404 not_found"))
async def revoke_key(key_id: str, principal: Admin, org: Org, db: DbSession, actor: AuditActor) -> Response:
    await actions.revoke_key(db, org.org_id, key_id, actor)
    return Response(status_code=204)
