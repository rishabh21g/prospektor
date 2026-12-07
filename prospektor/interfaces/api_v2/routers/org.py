"""Organisation, members, invitations and the audit log."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response
from pydantic import AwareDatetime

from prospektor.core.identity import actions, invitations, orgs
from prospektor.core.identity.errors import Invalid
from prospektor.core.principal import Principal
from prospektor.interfaces.api_v2 import seams
from prospektor.interfaces.api_v2.deps import (
    AuditActor,
    DbSession,
    Org,
    require_role,
    require_scope,
    require_session,
)
from prospektor.interfaces.api_v2.errors import error_responses
from prospektor.interfaces.api_v2.org_searches import announce_cancelled, cancel_open
from prospektor.interfaces.api_v2.pagination import (
    PageParams,
    binding_of,
    cut,
    decode_cursor,
    encode_cursor,
    invalid_cursor,
    page_params,
)
from prospektor.interfaces.api_v2.policy import route_policy
from prospektor.interfaces.api_v2.routers._identity import (
    Accounts,
    Caller,
    IdentityRoute,
    Shared,
    session_body,
    transaction,
)
from prospektor.interfaces.api_v2.schemas.auth import Org as OrgBody
from prospektor.interfaces.api_v2.schemas.auth import SessionInfo
from prospektor.interfaces.api_v2.schemas.org import (
    AuditEntry,
    AuditPage,
    Invitation,
    InvitationCreate,
    InvitationCreated,
    InvitationList,
    InvitationLookup,
    InvitationOffer,
    Member,
    MemberPage,
    OrgCreate,
    OrgDelete,
    OrgDeleted,
    OrgPatch,
    RolePatch,
)

router = APIRouter(tags=["org"], route_class=IdentityRoute)

SignedInUser = Annotated[Principal, Depends(require_session())]
AnyMember = Annotated[Principal, Depends(require_role("member"))]
Admin = Annotated[Principal, Depends(require_role("admin"))]
Owner = Annotated[Principal, Depends(require_role("owner"))]
Paging = Annotated[PageParams, Depends(page_params)]


@router.post("/orgs", status_code=201)
@route_policy(idempotent=True)
async def create_org(body: OrgCreate, principal: SignedInUser, db: DbSession, actor: AuditActor) -> OrgBody:
    """A further organisation: the caller owns it and the session moves to it. No starting credits."""
    if not body.accept_terms:
        raise Invalid("accept_terms", "must be true")
    org, _ = await actions.create_org(db, principal, body.name, body.country, actor)
    return OrgBody(**org.model_dump())


@router.get("/org")
async def get_org(principal: Annotated[Principal, Depends(require_scope("read"))], org: Org, db: DbSession) -> OrgBody:
    return OrgBody(**(await orgs.get(db, org.org_id)).model_dump())


@router.patch("/org")
async def update_org(body: OrgPatch, principal: Admin, org: Org, db: DbSession, actor: AuditActor) -> OrgBody:
    settings = body.settings.model_dump(exclude_none=True) if body.settings else {}
    updated = await actions.update_org(db, org.org_id, actor, name=body.name, country=body.country, settings=settings)
    return OrgBody(**updated.model_dump())


@router.delete("/org", status_code=202, responses=error_responses("422 validation_failed", "401 invalid_credentials"))
async def delete_org(
    body: OrgDelete,
    principal: Owner,
    org: Org,
    identity: Accounts,
    resources: Shared,
    actor: AuditActor,
    announce: Annotated[seams.Announce, Depends(seams.get_announce)],
) -> OrgDeleted:
    """Soft delete: keys revoked and open searches cancelled now, the data purged after 30 days."""
    await identity.confirm_password(principal, body.current_password, always=True)
    async with transaction(resources, org.org_id) as db:
        purge_after = await actions.delete_org(db, org.org_id, body.confirm_name, actor)
        cancelled = await cancel_open(db, org.org_id)
    await announce_cancelled(announce, cancelled)
    return OrgDeleted(purge_after=purge_after)


@router.get("/org/members")
async def list_members(principal: AnyMember, org: Org, db: DbSession, page: Paging, resources: Shared) -> MemberPage:
    secret = resources.settings.secret_bytes
    after = None
    if page.cursor:
        position = decode_cursor(secret, page.cursor, binding_of(list="members"))
        if not isinstance(position.get("at"), str) or not isinstance(position.get("id"), str):
            raise invalid_cursor()
        after = (position["at"], position["id"])
    rows, more = cut(await orgs.members(db, org.org_id, limit=page.limit + 1, after=after), page.limit)
    cursor = None
    if more:
        last = rows[-1]
        cursor = encode_cursor(secret, {"at": last.joined_at.isoformat(), "id": last.user_id}, binding_of(list="members"))
    return MemberPage(data=[Member(**row.model_dump()) for row in rows], next_cursor=cursor)


@router.patch(
    "/org/members/{user_id}",
    responses=error_responses(
        "409 last_owner",
        "403 forbidden",
        "404 not_found",
        "422 validation_failed",
        "401 invalid_credentials",
    ),
)
async def change_role(
    user_id: str, body: RolePatch, principal: Admin, org: Org, identity: Accounts, resources: Shared, actor: AuditActor
) -> Member:
    """An admin moves people between member and admin; the owner role is an owner's to grant or remove."""
    if body.role == "owner" and principal.role == "owner":
        await identity.confirm_password(principal, body.current_password)
    async with transaction(resources, org.org_id) as db:
        member = await actions.change_role(db, org.org_id, user_id, body.role, actor)
    return Member(**member.model_dump())


@router.delete(
    "/org/members/{user_id}",
    status_code=204,
    responses=error_responses("409 last_owner", "403 forbidden", "404 not_found"),
)
async def remove_member(user_id: str, principal: AnyMember, org: Org, db: DbSession, actor: AuditActor) -> Response:
    """Admins remove others; `me` leaves, in any role. The service enforces which is which."""
    target = principal.user_id or "" if user_id == "me" else user_id
    await actions.remove_member(db, org.org_id, target, actor)
    return Response(status_code=204)


@router.get("/org/invitations")
async def list_invitations(principal: Admin, org: Org, db: DbSession) -> InvitationList:
    pending = await invitations.pending(db, org.org_id)
    return InvitationList(data=[Invitation(**invitation.model_dump()) for invitation in pending])


@router.post("/org/invitations", status_code=201, responses=error_responses("409 conflict", "422 validation_failed"))
@route_policy(idempotent=True)
async def invite(
    body: InvitationCreate, principal: Admin, org: Org, db: DbSession, actor: AuditActor, identity: Accounts
) -> InvitationCreated:
    invitation, mail = await actions.invite(
        db, principal, body.email, body.role, actor, origin=identity.deployment.origin, settings=identity.settings
    )
    await identity.mailer.send(mail)
    return InvitationCreated(**invitation.model_dump(), accept_url=mail.link)


@router.delete("/org/invitations/{invitation_id}", status_code=204, responses=error_responses("404 not_found"))
async def revoke_invitation(invitation_id: str, principal: Admin, org: Org, db: DbSession, actor: AuditActor) -> Response:
    await actions.revoke_invitation(db, org.org_id, invitation_id, actor)
    return Response(status_code=204)


@router.post("/invitations/lookup", responses=error_responses("422 invalid_token"))
@route_policy(rate_class="auth", origin_check=True)
async def lookup_invitation(body: InvitationLookup, db: DbSession, identity: Accounts, client: Caller) -> InvitationOffer:
    """The token travels in the body, so it never lands in an access log."""
    await identity.throttle.take("invitation", ip=client.subject)
    return InvitationOffer(**(await invitations.offer(db, body.token)).model_dump())


@router.post("/invitations/accept", responses=error_responses("422 invalid_token", "403 invitation_email_mismatch"))
@route_policy(rate_class="auth")
async def accept_invitation(
    body: InvitationLookup,
    principal: SignedInUser,
    db: DbSession,
    actor: AuditActor,
    identity: Accounts,
    client: Caller,
    resources: Shared,
) -> SessionInfo:
    await identity.throttle.take("invitation", ip=client.subject)
    joined = await actions.accept_invitation(db, principal, body.token, actor)
    return await session_body(db, resources, joined)


@router.get("/org/audit-log")
async def audit_log(
    principal: Admin,
    org: Org,
    db: DbSession,
    page: Paging,
    resources: Shared,
    actor_id: Annotated[str | None, Query(max_length=64)] = None,
    action: Annotated[str | None, Query(max_length=64)] = None,
    from_: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    to: AwareDatetime | None = None,
) -> AuditPage:
    secret = resources.settings.secret_bytes
    binding = binding_of(list="audit", actor_id=actor_id, action=action, from_=from_, to=to)
    before = None
    if page.cursor:
        before = decode_cursor(secret, page.cursor, binding).get("id")
        if not isinstance(before, int):
            raise invalid_cursor()
    found = await orgs.audit_entries(
        db, org.org_id, limit=page.limit + 1, before=before, actor_id=actor_id, action=action, from_at=from_, to_at=to
    )
    rows, more = cut(found, page.limit)
    cursor = encode_cursor(secret, {"id": rows[-1].id}, binding) if more else None
    return AuditPage(data=[AuditEntry(**row.model_dump()) for row in rows], next_cursor=cursor)
