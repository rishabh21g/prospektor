"""What a signed-in user does to their sessions, org, members, invitations and keys.

Each runs in the caller's transaction and writes its audit row there, so the two commit together.
"""

from dataclasses import replace
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.audit import Actor, audit
from prospektor.core.identity import api_keys, invitations, orgs, sessions, users
from prospektor.core.identity.errors import EmailNotVerified, Invalid, NotFound
from prospektor.core.identity.links import link
from prospektor.core.identity.mail import Mail
from prospektor.core.identity.models import (
    ApiKey,
    Invitation,
    Member,
    Organisation,
    SessionInfo,
    User,
)
from prospektor.core.identity.secrets_ import email_digest
from prospektor.core.identity.settings import IdentitySettings
from prospektor.core.principal import Principal


async def session_info(db: AsyncSession, principal: Principal) -> SessionInfo:
    """Who is signed in, where, and what else they belong to: the body of `GET /auth/session`."""
    user_id = principal.user_id or ""
    return SessionInfo(
        user=await users.get(db, user_id),
        org=await orgs.get(db, principal.org_id) if principal.org_id else None,
        role=principal.role if principal.org_id else None,
        memberships=await orgs.memberships(db, user_id),
        session=await sessions.get(db, principal.session_id or ""),
    )


async def logout(db: AsyncSession, principal: Principal, actor: Actor) -> None:
    if await sessions.revoke(db, principal.session_id or "", sessions.LOGOUT):
        await audit(db, actor, "auth.logout", target_type="session", target_id=principal.session_id)


async def logout_all(db: AsyncSession, principal: Principal, actor: Actor) -> None:
    ended = await sessions.revoke_all(db, principal.user_id or "", sessions.LOGOUT_ALL)
    await audit(db, actor, "auth.logout_all", target_type="user", target_id=principal.user_id, meta={"sessions_ended": ended})


async def revoke_session(db: AsyncSession, principal: Principal, session_id: str, actor: Actor) -> None:
    await sessions.revoke_own(db, principal.user_id or "", session_id)
    await audit(db, actor, "auth.session.revoked", target_type="session", target_id=session_id)


async def switch_org(db: AsyncSession, principal: Principal, org_id: str) -> Principal:
    """Make another of the user's orgs the active one. NotFound when they are not a member of it."""
    held = {membership.org_id: membership.role for membership in await orgs.memberships(db, principal.user_id or "")}
    if org_id not in held:
        raise NotFound()
    await sessions.switch(db, principal.session_id or "", org_id)
    return principal.model_copy(update={"org_id": org_id, "role": held[org_id]})


async def rename_user(db: AsyncSession, principal: Principal, name: str) -> User:
    return await users.rename(db, principal.user_id or "", name)


async def create_org(
    db: AsyncSession, principal: Principal, name: str, country: str | None, actor: Actor
) -> tuple[Organisation, Principal]:
    """A further org, owned by the caller, whose session moves to it. No starting credits."""
    org = await orgs.create(db, name, country, principal.user_id or "")
    await sessions.switch(db, principal.session_id or "", org.id)
    await audit(db, replace(actor, org_id=org.id), "org.create", target_type="org", target_id=org.id)
    return org, principal.model_copy(update={"org_id": org.id, "role": "owner"})


async def update_org(
    db: AsyncSession, org_id: str, actor: Actor, *, name: str | None, country: str | None, settings: dict[str, Any]
) -> Organisation:
    org = await orgs.update(db, org_id, name=name, country=country, settings=settings)
    changed = sorted([*(["name"] if name else []), *(["country"] if country else []), *settings])
    await audit(db, actor, "org.update", target_type="org", target_id=org_id, meta={"changed": changed})
    return org


async def delete_org(db: AsyncSession, org_id: str, confirm_name: str, actor: Actor) -> datetime:
    """Soft-delete the org once its name is typed back. Returns when its data is purged."""
    await orgs.lock(db, org_id)
    if (await orgs.get(db, org_id)).name != confirm_name:
        raise Invalid("confirm_name", "does not match the organisation's name")
    purge_after = await orgs.soft_delete(db, org_id, actor.actor_id)
    await audit(db, actor, "org.delete", target_type="org", target_id=org_id)
    return purge_after


async def change_role(db: AsyncSession, org_id: str, user_id: str, role: str, actor: Actor) -> Member:
    member, was = await orgs.change_role(db, org_id, actor.actor_id or "", user_id, role)
    if was != role:
        await audit(db, actor, "member.role_changed", target_type="user", target_id=user_id, meta={"from": was, "to": role})
    return member


async def remove_member(db: AsyncSession, org_id: str, user_id: str, actor: Actor) -> None:
    was = await orgs.remove_member(db, org_id, actor.actor_id or "", user_id)
    await audit(db, actor, "member.removed", target_type="user", target_id=user_id, meta={"role": was})


async def invite(
    db: AsyncSession, principal: Principal, email: str, role: str, actor: Actor, *, origin: str, settings: IdentitySettings
) -> tuple[Invitation, Mail]:
    """Create the invitation; the mail carries the link, which the API also returns once as `accept_url`."""
    invitation, secret = await invitations.invite(
        db,
        principal.org_id or "",
        users.clean_email(email),
        role,
        inviter_id=principal.user_id,
        inviter_role=principal.role or "member",
        days=settings.invite_days,
    )
    meta = {"role": role, "email_sha256": email_digest(invitation.email)}
    await audit(db, actor, "member.invited", target_type="invitation", target_id=invitation.id, meta=meta)
    return invitation, Mail(template="invite", to=invitation.email, link=link(origin, "invite", secret))


async def revoke_invitation(db: AsyncSession, org_id: str, invitation_id: str, actor: Actor) -> None:
    await invitations.revoke(db, org_id, invitation_id)
    await audit(db, actor, "member.invite_revoked", target_type="invitation", target_id=invitation_id)


async def accept_invitation(db: AsyncSession, principal: Principal, secret: str, actor: Actor) -> Principal:
    """Join the inviting org as the signed-in user, whose email must be the invited one, and switch to it."""
    user = await users.get(db, principal.user_id or "")
    org_id, _, joined = await invitations.accept(db, secret, user.id, user.email)
    role = await orgs.role_of(db, org_id, user.id)
    await sessions.switch(db, principal.session_id or "", org_id)
    if joined:
        await audit(db, replace(actor, org_id=org_id), "member.joined", target_type="user", target_id=user.id, meta={"role": role})
    return principal.model_copy(update={"org_id": org_id, "role": role})


async def create_key(
    db: AsyncSession,
    principal: Principal,
    actor: Actor,
    *,
    label: str,
    scopes: list[str],
    expires_at: datetime | None,
    verification_required: bool,
) -> tuple[ApiKey, str]:
    if verification_required and not (await users.get(db, principal.user_id or "")).email_verified:
        raise EmailNotVerified()
    key, secret = await api_keys.create(
        db, principal.org_id or "", label=label, scopes=scopes, expires_at=expires_at, created_by=principal.user_id
    )
    await audit(db, actor, "api_key.created", target_type="api_key", target_id=key.id, meta={"scopes": key.scopes})
    return key, secret


async def revoke_key(db: AsyncSession, org_id: str, key_id: str, actor: Actor) -> None:
    await api_keys.revoke(db, org_id, key_id, actor.actor_id if actor.actor_type == "user" else None)
    await audit(db, actor, "api_key.revoked", target_type="api_key", target_id=key_id)
