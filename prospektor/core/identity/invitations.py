"""Invitations: an `auth_tokens` row of purpose `invite`, single-use, valid seven days."""

from datetime import timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.identity import orgs, tokens
from prospektor.core.identity.errors import Conflict, Forbidden, Invalid, InvitationEmailMismatch, NotFound
from prospektor.core.identity.models import Invitation, InvitationOffer
from prospektor.core.principal import ROLE_RANK

MAX_PENDING = 50

_PENDING = """
SELECT id, email, role, created_by AS invited_by, created_at, expires_at FROM auth_tokens
 WHERE org_id = :org_id AND purpose = 'invite' AND used_at IS NULL AND expires_at > now()
"""
_LIST = text(_PENDING + " ORDER BY created_at, id")
_COUNT = text(f"SELECT count(*) FROM ({_PENDING}) pending")
_IS_MEMBER = text("""
SELECT EXISTS (SELECT 1 FROM memberships m JOIN users u ON u.id = m.user_id
                WHERE m.org_id = :org_id AND u.email = CAST(:email AS citext))
""")
_REPLACE = text("""
DELETE FROM auth_tokens
 WHERE org_id = :org_id AND purpose = 'invite' AND used_at IS NULL AND email = CAST(:email AS citext)
""")
_REVOKE = text("""
DELETE FROM auth_tokens WHERE id = :id AND org_id = :org_id AND purpose = 'invite' AND used_at IS NULL
RETURNING email
""")
_ORG_NAME = text("SELECT name FROM orgs WHERE id = :id AND deleted_at IS NULL")


async def invite(
    db: AsyncSession, org_id: str, email: str, role: str, *, inviter_id: str | None, inviter_role: str, days: int
) -> tuple[Invitation, str]:
    """Create an invitation and return it with the link secret. One for the same address is replaced.

    Under the org lock, so the 50-pending cap and "already a member" hold for concurrent invitations.
    """
    if ROLE_RANK[inviter_role] < ROLE_RANK["admin"] or (role == "owner" and inviter_role != "owner"):
        raise Forbidden("Only an owner can invite an owner.")
    await orgs.lock(db, org_id)
    scope = {"org_id": org_id, "email": email}
    if (await db.execute(_IS_MEMBER, scope)).scalar():
        raise Conflict("This person is already a member.")
    await db.execute(_REPLACE, scope)
    if (await db.execute(_COUNT, {"org_id": org_id})).scalar_one() >= MAX_PENDING:
        raise Invalid("email", f"an organisation can have {MAX_PENDING} pending invitations")
    row, secret = await tokens.issue(
        db, tokens.INVITE, email, timedelta(days=days), org_id=org_id, role=role, created_by=inviter_id
    )
    invitation = Invitation(
        id=row.id, email=row.email, role=row.role, invited_by=row.created_by,
        created_at=row.created_at, expires_at=row.expires_at,
    )
    return invitation, secret


async def pending(db: AsyncSession, org_id: str) -> list[Invitation]:
    return [Invitation.model_validate(row) for row in await db.execute(_LIST, {"org_id": org_id})]


async def revoke(db: AsyncSession, org_id: str, invitation_id: str) -> str:
    """Delete a pending invitation of this org and return its address. Raises NotFound."""
    row = (await db.execute(_REVOKE, {"id": invitation_id, "org_id": org_id})).one_or_none()
    if row is None:
        raise NotFound()
    return row.email


async def offer(db: AsyncSession, secret: str) -> InvitationOffer:
    token = await tokens.peek(db, tokens.INVITE, secret)
    name = (await db.execute(_ORG_NAME, {"id": token.org_id})).scalar_one_or_none()
    if name is None:
        raise tokens.InvalidToken()
    return InvitationOffer(org_name=name, role=token.role, email=token.email, expires_at=token.expires_at)


async def accept(db: AsyncSession, secret: str, user_id: str, user_email: str) -> tuple[str, str, bool]:
    """Use the invitation for `user_id` and return `(org_id, role, joined)`.

    The org is locked before the token is used, the order `invite` takes them in, so an accept and
    a re-invitation of the same address cannot deadlock. Using the token is one statement: of two
    accepts one wins and the other is told the link is not valid. A wrong address raises, and the
    caller's rollback leaves the token unused.
    """
    org_id = (await tokens.peek(db, tokens.INVITE, secret)).org_id
    try:
        await orgs.lock(db, org_id)
    except NotFound:
        raise tokens.InvalidToken() from None
    token = await tokens.use(db, tokens.INVITE, secret)
    if token.email.lower() != user_email.lower():
        raise InvitationEmailMismatch()
    joined = await orgs.add_member(db, token.org_id, user_id, token.role, invited_by=token.created_by)
    return token.org_id, token.role, joined
