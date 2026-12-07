"""`orgs` and `memberships`: organisations, members, roles and the last-owner rule.

Every change to who belongs to an org first locks the org row (FOR NO KEY UPDATE, the lock the
credit ledger takes) and reads roles after it, so two changes to one org run one after the other
and the second sees what the first did. An org therefore never loses its last owner.
"""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.identity import sessions
from prospektor.core.identity.errors import Forbidden, LastOwner, NotFound
from prospektor.core.identity.models import AuditEntry, Member, MembershipOf, Organisation, OrgSettings
from prospektor.core.principal import ROLE_RANK

PURGE_AFTER = timedelta(days=30)
DEFAULT_NAME = "My workspace"
PUBLIC_MAIL_DOMAINS = frozenset(
    "gmail.com googlemail.com outlook.com hotmail.com live.com msn.com yahoo.com yahoo.co.uk ymail.com "
    "icloud.com me.com mac.com proton.me protonmail.com pm.me aol.com gmx.com gmx.de gmx.net web.de "
    "mail.com yandex.com yandex.ru zoho.com hey.com fastmail.com tutanota.com tuta.com qq.com 163.com".split()
)

_ORG = "id, name, country, settings, created_at"

_INSERT = text(f"""
INSERT INTO orgs (id, name, country, settings) VALUES (:id, :name, :country, CAST(:settings AS jsonb))
RETURNING {_ORG}
""")
# When the acceptable-use terms were accepted, and by whom.
_ACCEPT_TERMS = text("""
UPDATE orgs
   SET settings = settings || jsonb_build_object(
           'acceptable_use_accepted_at', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24\\:MI\\:SS"Z"'),
           'acceptable_use_accepted_by', CAST(:user_id AS text))
 WHERE id = :id
""")
_GET = text(f"SELECT {_ORG} FROM orgs WHERE id = :id AND deleted_at IS NULL")
_LOCK = text("SELECT id FROM orgs WHERE id = :id AND deleted_at IS NULL FOR NO KEY UPDATE")
_LOCK_MANY = text("SELECT id FROM orgs WHERE id = ANY(CAST(:ids AS text[])) AND deleted_at IS NULL ORDER BY id FOR NO KEY UPDATE")

_UPDATE = text(f"""
UPDATE orgs
   SET name = coalesce(:name, name), country = coalesce(:country, country),
       settings = settings || CAST(:settings AS jsonb), updated_at = now()
 WHERE id = :id AND deleted_at IS NULL
RETURNING {_ORG}
""")

_SOFT_DELETE = text("""
UPDATE orgs SET deleted_at = now(), updated_at = now() WHERE id = :id AND deleted_at IS NULL
RETURNING deleted_at
""")
_REVOKE_KEYS = text("""
UPDATE api_keys SET revoked_at = now(), revoked_by = :by WHERE org_id = :id AND revoked_at IS NULL
""")
_DROP_PENDING = text("DELETE FROM auth_tokens WHERE org_id = :id AND used_at IS NULL")
_UNSET_ACTIVE = text("UPDATE sessions SET active_org_id = NULL WHERE active_org_id = :id")

_ADD_MEMBER = text("""
INSERT INTO memberships (org_id, user_id, role, invited_by) VALUES (:org_id, :user_id, :role, :invited_by)
ON CONFLICT (org_id, user_id) DO NOTHING
RETURNING role
""")
_ROLES = text("SELECT user_id, role FROM memberships WHERE org_id = :org_id AND user_id = ANY(CAST(:users AS text[]))")
_COUNTS = text("""
SELECT count(*) FILTER (WHERE role = 'owner') AS owners, count(*) AS members
  FROM memberships WHERE org_id = :org_id
""")
_SET_ROLE = text("UPDATE memberships SET role = :role WHERE org_id = :org_id AND user_id = :user_id")
_REMOVE = text("DELETE FROM memberships WHERE org_id = :org_id AND user_id = :user_id")

_MEMBER = """
SELECT m.user_id, u.email, u.name, m.role, m.created_at AS joined_at, u.last_login_at
  FROM memberships m JOIN users u ON u.id = m.user_id
"""
_ONE_MEMBER = text(_MEMBER + " WHERE m.org_id = :org_id AND m.user_id = :user_id")
_MEMBERS = text(
    _MEMBER
    + """
 WHERE m.org_id = :org_id
   AND (CAST(:after_at AS timestamptz) IS NULL OR (m.created_at, m.user_id) > (CAST(:after_at AS timestamptz), CAST(:after_id AS text)))
 ORDER BY m.created_at, m.user_id
 LIMIT :limit
"""
)

_MEMBERSHIPS = text("""
SELECT m.org_id, o.name AS org_name, m.role
  FROM memberships m JOIN orgs o ON o.id = m.org_id AND o.deleted_at IS NULL
 WHERE m.user_id = :user_id
 ORDER BY m.created_at, m.org_id
""")

# The org the user worked in last, else their oldest membership.
_HOME = text("""
SELECT m.org_id
  FROM memberships m JOIN orgs o ON o.id = m.org_id AND o.deleted_at IS NULL
 WHERE m.user_id = :user_id
 ORDER BY (SELECT max(s.last_seen_at) FROM sessions s
            WHERE s.user_id = m.user_id AND s.active_org_id = m.org_id) DESC NULLS LAST,
          m.created_at, m.org_id
 LIMIT 1
""")

_JOINED = text("""
SELECT m.org_id FROM memberships m JOIN orgs o ON o.id = m.org_id AND o.deleted_at IS NULL
 WHERE m.user_id = :user_id
""")
_HAS_MEMBERS = text("SELECT EXISTS (SELECT 1 FROM memberships WHERE org_id = :org_id)")

# Starting credits held back until the address is verified are owed to the org the sign-up created.
GRANT_MARK = "signup_grant_for"
_HELD_GRANT = text("SELECT id FROM orgs WHERE settings ->> 'signup_grant_for' = :user_id AND deleted_at IS NULL")
_CLEAR_GRANT = text("UPDATE orgs SET settings = settings - 'signup_grant_for' WHERE id = :id")

_AUDIT = text("""
SELECT id, at, actor_type, actor_id, action, target_type, target_id, host(ip) AS ip, meta
  FROM audit_log
 WHERE org_id = :org_id
   AND (CAST(:actor_id AS text) IS NULL OR actor_id = :actor_id)
   AND (CAST(:action AS text) IS NULL OR action LIKE CAST(:action AS text) || '%')
   AND (CAST(:from_at AS timestamptz) IS NULL OR at >= CAST(:from_at AS timestamptz))
   AND (CAST(:to_at AS timestamptz) IS NULL OR at < CAST(:to_at AS timestamptz))
   AND (CAST(:before AS bigint) IS NULL OR id < CAST(:before AS bigint))
 ORDER BY id DESC
 LIMIT :limit
""")


_FIND = text("SELECT id, name FROM orgs WHERE (id = :ref OR name = :ref) AND deleted_at IS NULL ORDER BY id")
_EVERY = text("""
SELECT o.id, o.name, o.credit_balance, o.created_at,
       (SELECT count(*) FROM memberships m WHERE m.org_id = o.id) AS members
  FROM orgs o WHERE o.deleted_at IS NULL ORDER BY o.created_at, o.id
""")


def default_name(email: str) -> str:
    """The org a sign-up creates when none is named: the email's domain, unless it is a public mail host."""
    domain = email.rpartition("@")[2].lower()
    return DEFAULT_NAME if not domain or domain in PUBLIC_MAIL_DOMAINS else domain


def _organisation(row: Row[Any]) -> Organisation:
    known = {name: row.settings[name] for name in OrgSettings.model_fields if name in row.settings}
    return Organisation(
        id=row.id, name=row.name, country=row.country, settings=OrgSettings(**known), created_at=row.created_at
    )


async def lock(db: AsyncSession, org_id: str) -> None:
    """Take the org's row lock for the rest of the transaction. Raises NotFound for a deleted org."""
    if (await db.execute(_LOCK, {"id": org_id})).first() is None:
        raise NotFound()


async def create(db: AsyncSession, name: str, country: str | None, owner_id: str) -> Organisation:
    """A new org with `owner_id` as its owner, recording that they accepted the terms."""
    scope = {"id": ids.new_id("org"), "name": name.strip(), "country": country, "settings": "{}"}
    row = (await db.execute(_INSERT, scope)).one()
    await accept_terms(db, row.id, owner_id)
    await add_member(db, row.id, owner_id, "owner")
    return _organisation(row)


async def create_unowned(db: AsyncSession, name: str) -> Organisation:
    """The operator's `org create`: no members, keys or credits yet. Its first owner comes by invitation."""
    scope = {"id": ids.new_id("org"), "name": name.strip(), "country": None, "settings": "{}"}
    return _organisation((await db.execute(_INSERT, scope)).one())


async def find(db: AsyncSession, ref: str) -> list[Row[Any]]:
    """Orgs with this id or this name. Names are not unique in v2, so there may be several."""
    return list((await db.execute(_FIND, {"ref": ref})).all())


async def everything(db: AsyncSession) -> list[Row[Any]]:
    return list((await db.execute(_EVERY)).all())


async def accept_terms(db: AsyncSession, org_id: str, user_id: str) -> None:
    await db.execute(_ACCEPT_TERMS, {"id": org_id, "user_id": user_id})


async def get(db: AsyncSession, org_id: str) -> Organisation:
    row = (await db.execute(_GET, {"id": org_id})).one_or_none()
    if row is None:
        raise NotFound()
    return _organisation(row)


async def update(
    db: AsyncSession, org_id: str, *, name: str | None, country: str | None, settings: Mapping[str, Any]
) -> Organisation:
    row = (
        await db.execute(
            _UPDATE, {"id": org_id, "name": name, "country": country, "settings": json.dumps(dict(settings))}
        )
    ).one_or_none()
    if row is None:
        raise NotFound()
    return _organisation(row)


async def put_setting(db: AsyncSession, org_id: str, settings: Mapping[str, Any]) -> None:
    await db.execute(_UPDATE, {"id": org_id, "name": None, "country": None, "settings": json.dumps(dict(settings))})


async def held_grant_org(db: AsyncSession, user_id: str) -> str | None:
    return (await db.execute(_HELD_GRANT, {"user_id": user_id})).scalars().first()


async def clear_held_grant(db: AsyncSession, org_id: str) -> None:
    await db.execute(_CLEAR_GRANT, {"id": org_id})


async def soft_delete(db: AsyncSession, org_id: str, by: str | None) -> datetime:
    """Mark the org deleted, revoke its keys and drop its pending invitations. Returns when it is purged."""
    row = (await db.execute(_SOFT_DELETE, {"id": org_id})).one_or_none()
    if row is None:
        raise NotFound()
    scope = {"id": org_id, "by": by}
    await db.execute(_REVOKE_KEYS, scope)
    await db.execute(_DROP_PENDING, {"id": org_id})
    await db.execute(_UNSET_ACTIVE, {"id": org_id})
    return row.deleted_at + PURGE_AFTER


async def add_member(db: AsyncSession, org_id: str, user_id: str, role: str, invited_by: str | None = None) -> bool:
    """False when the user already belongs to the org; their role is then left as it is."""
    scope = {"org_id": org_id, "user_id": user_id, "role": role, "invited_by": invited_by}
    return (await db.execute(_ADD_MEMBER, scope)).first() is not None


async def has_members(db: AsyncSession, org_id: str) -> bool:
    return bool((await db.execute(_HAS_MEMBERS, {"org_id": org_id})).scalar())


async def roles(db: AsyncSession, org_id: str, user_ids: Sequence[str]) -> dict[str, str]:
    rows = await db.execute(_ROLES, {"org_id": org_id, "users": list(user_ids)})
    return {row.user_id: row.role for row in rows}


async def role_of(db: AsyncSession, org_id: str, user_id: str) -> str | None:
    return (await roles(db, org_id, [user_id])).get(user_id)


async def memberships(db: AsyncSession, user_id: str) -> list[MembershipOf]:
    return [MembershipOf.model_validate(row) for row in await db.execute(_MEMBERSHIPS, {"user_id": user_id})]


async def home(db: AsyncSession, user_id: str) -> str | None:
    return (await db.execute(_HOME, {"user_id": user_id})).scalar_one_or_none()


async def member(db: AsyncSession, org_id: str, user_id: str) -> Member:
    row = (await db.execute(_ONE_MEMBER, {"org_id": org_id, "user_id": user_id})).one_or_none()
    if row is None:
        raise NotFound()
    return Member.model_validate(row)


async def members(
    db: AsyncSession, org_id: str, *, limit: int, after: tuple[str, str] | None = None
) -> list[Member]:
    """Ordered by when they joined. `after` is `(joined_at, user_id)` of the last row already seen."""
    after_at, after_id = after or (None, None)
    rows = await db.execute(_MEMBERS, {"org_id": org_id, "limit": limit, "after_at": after_at, "after_id": after_id})
    return [Member.model_validate(row) for row in rows]


async def _owners(db: AsyncSession, org_id: str) -> int:
    return (await db.execute(_COUNTS, {"org_id": org_id})).one().owners


async def change_role(db: AsyncSession, org_id: str, actor_id: str, user_id: str, role: str) -> tuple[Member, str]:
    """Set a member's role and return the member and the role they had.

    An admin may move people between member and admin. Granting or taking the owner role needs an
    owner, and the last owner cannot be lowered: 409, whoever asks.
    """
    await lock(db, org_id)
    held = await roles(db, org_id, [actor_id, user_id])
    actor_role, was = held.get(actor_id), held.get(user_id)
    if actor_role is None or ROLE_RANK[actor_role] < ROLE_RANK["admin"]:
        raise Forbidden()
    if was is None:
        raise NotFound()
    if "owner" in (was, role) and actor_role != "owner":
        raise Forbidden("Only an owner can grant or remove the owner role.")
    if was == "owner" and role != "owner" and await _owners(db, org_id) <= 1:
        raise LastOwner()
    if was != role:
        await db.execute(_SET_ROLE, {"org_id": org_id, "user_id": user_id, "role": role})
    return await member(db, org_id, user_id), was


async def remove_member(db: AsyncSession, org_id: str, actor_id: str, user_id: str) -> str:
    """Remove a member, or leave (`actor_id == user_id`, allowed in any role). Returns the role they had."""
    await lock(db, org_id)
    held = await roles(db, org_id, [actor_id, user_id])
    actor_role, was = held.get(actor_id), held.get(user_id)
    if actor_role is None:
        raise Forbidden()
    if was is None:
        raise NotFound()
    if actor_id != user_id:
        if ROLE_RANK[actor_role] < ROLE_RANK["admin"]:
            raise Forbidden()
        if was == "owner" and actor_role != "owner":
            raise Forbidden("Only an owner can remove an owner.")
    if was == "owner" and await _owners(db, org_id) <= 1:
        raise LastOwner()
    await db.execute(_REMOVE, {"org_id": org_id, "user_id": user_id})
    await sessions.leave_org(db, user_id, org_id)
    return was


async def release_ownerships(db: AsyncSession, user_id: str) -> list[str]:
    """Before an account is deleted: every org it owns must keep an owner or go with it.

    An org with other members and no other owner refuses the deletion (LastOwner). An org with
    nobody else is deleted with the account. Returns the orgs deleted. Every org the user belongs
    to is locked, in id order, so no role of theirs changes between this check and the delete.
    """
    joined = sorted((await db.execute(_JOINED, {"user_id": user_id})).scalars())
    locked = list((await db.execute(_LOCK_MANY, {"ids": joined})).scalars())
    alone: list[str] = []
    for org_id in locked:
        if await role_of(db, org_id, user_id) != "owner":
            continue
        counts = (await db.execute(_COUNTS, {"org_id": org_id})).one()
        if counts.owners > 1:
            continue
        if counts.members > 1:
            raise LastOwner("Give another member the owner role, or delete the organisation, first.")
        alone.append(org_id)
    for org_id in alone:
        await soft_delete(db, org_id, None)
    return alone


async def audit_entries(
    db: AsyncSession,
    org_id: str,
    *,
    limit: int,
    before: int | None = None,
    actor_id: str | None = None,
    action: str | None = None,
    from_at: datetime | None = None,
    to_at: datetime | None = None,
) -> list[AuditEntry]:
    """The org's audit log, newest first. `action` is a prefix (`member.`)."""
    scope = {"org_id": org_id, "limit": limit, "before": before, "actor_id": actor_id, "action": action}
    rows = await db.execute(_AUDIT, scope | {"from_at": from_at, "to_at": to_at})
    return [AuditEntry.model_validate(row) for row in rows]
