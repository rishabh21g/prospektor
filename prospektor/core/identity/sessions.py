"""`sessions`: server-side browser sessions. The cookie value is stored only as SHA-256.

Every comparison with a time uses the database clock, so replicas need not agree on theirs.
"""

from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core import ids
from prospektor.core.identity.errors import NotFound
from prospektor.core.identity.models import Client, SessionRecord, SignedIn
from prospektor.core.identity.secrets_ import digest, new_secret
from prospektor.core.identity.settings import IdentitySettings

TOUCH_SECONDS = 60
MAX_USER_AGENT = 400

LOGOUT = "logout"
LOGOUT_ALL = "logout_all"
PASSWORD_CHANGE = "password_change"
ADMIN = "admin"
REUSE = "reuse"

_CREATE = text("""
INSERT INTO sessions (id, user_id, active_org_id, token_hash, expires_at, ip, user_agent)
VALUES (:id, :user_id, :org_id, :token_hash, now() + :days * interval '1 day', CAST(:ip AS inet), :user_agent)
""")

# One read per request: the session, whether it is still good, and the role in its active org.
_FIND = text("""
SELECT s.id, s.user_id, o.id AS org_id, m.role,
       s.token_hash = :token_hash AS current,
       s.revoked_at IS NOT NULL AS revoked,
       s.expires_at <= now() AS expired,
       s.last_seen_at < now() - :idle_days * interval '1 day' AS idle,
       coalesce(s.prev_valid_until < now(), true) AS grace_over,
       s.rotated_at < now() - :rotate_hours * interval '1 hour' AS rotation_due,
       s.last_seen_at < now() - :touch * interval '1 second' AS touch_due,
       u.disabled_at IS NOT NULL AS disabled,
       greatest(0, extract(epoch FROM s.expires_at - now()))::integer AS seconds_left
  FROM sessions s
  JOIN users u ON u.id = s.user_id
  LEFT JOIN orgs o ON o.id = s.active_org_id AND o.deleted_at IS NULL
  LEFT JOIN memberships m ON m.org_id = o.id AND m.user_id = s.user_id
 WHERE s.token_hash = :token_hash OR s.prev_token_hash = :token_hash
""")

_TOUCH = text("""
UPDATE sessions SET last_seen_at = now()
 WHERE id = :id AND last_seen_at < now() - :touch * interval '1 second'
""")

# Conditional on the token still being the current one and still due: of concurrent requests one rotates.
_ROTATE = text("""
UPDATE sessions
   SET prev_token_hash = token_hash, prev_valid_until = now() + :grace * interval '1 second',
       token_hash = :fresh, rotated_at = now()
 WHERE id = :id AND token_hash = :token_hash AND revoked_at IS NULL
   AND rotated_at < now() - :rotate_hours * interval '1 hour'
RETURNING id
""")

_REVOKE = text("""
UPDATE sessions SET revoked_at = now(), revoked_reason = :reason
 WHERE id = :id AND revoked_at IS NULL
RETURNING id
""")

_REVOKE_OWN = text("""
UPDATE sessions SET revoked_at = now(), revoked_reason = :reason
 WHERE id = :id AND user_id = :user_id AND revoked_at IS NULL AND expires_at > now()
RETURNING id
""")

_REVOKE_ALL = text("""
UPDATE sessions SET revoked_at = now(), revoked_reason = :reason
 WHERE user_id = :user_id AND revoked_at IS NULL AND id IS DISTINCT FROM CAST(:keep AS text)
RETURNING id
""")

_LIVE = text("""
SELECT id, created_at, last_seen_at, expires_at, host(ip) AS ip, user_agent FROM sessions
 WHERE user_id = :user_id AND revoked_at IS NULL AND expires_at > now()
   AND last_seen_at >= now() - :idle_days * interval '1 day'
 ORDER BY last_seen_at DESC, id
""")

_ONE = text("""
SELECT id, created_at, last_seen_at, expires_at, host(ip) AS ip, user_agent FROM sessions WHERE id = :id
""")

_CREATED_RECENTLY = text("""
SELECT created_at >= now() - :minutes * interval '1 minute' FROM sessions WHERE id = :id
""")

_SWITCH = text("UPDATE sessions SET active_org_id = :org_id WHERE id = :id")

_LEAVE_ORG = text("""
UPDATE sessions SET active_org_id = NULL WHERE user_id = :user_id AND active_org_id = :org_id
""")


async def create(
    db: AsyncSession, user_id: str, org_id: str | None, client: Client, settings: IdentitySettings
) -> SignedIn:
    """A new row and a new token every time: an existing cookie is never upgraded (session fixation)."""
    token, session_id = new_secret(), ids.new_id("sess")
    await db.execute(
        _CREATE,
        {
            "id": session_id,
            "user_id": user_id,
            "org_id": org_id,
            "token_hash": digest(token),
            "days": settings.session_absolute_days,
            "ip": client.address,
            "user_agent": (client.user_agent or "")[:MAX_USER_AGENT] or None,
        },
    )
    return SignedIn(token=token, session_id=session_id, user_id=user_id, org_id=org_id)


async def find(db: AsyncSession, token: str, settings: IdentitySettings) -> Row[Any] | None:
    return (
        await db.execute(
            _FIND,
            {
                "token_hash": digest(token),
                "idle_days": settings.session_idle_days,
                "rotate_hours": settings.session_rotate_hours,
                "touch": TOUCH_SECONDS,
            },
        )
    ).one_or_none()


async def touch(db: AsyncSession, session_id: str) -> None:
    await db.execute(_TOUCH, {"id": session_id, "touch": TOUCH_SECONDS})


async def rotate(db: AsyncSession, session_id: str, token: str, settings: IdentitySettings) -> str | None:
    """Give the session a new token and keep the old one for the grace period. None when another request did."""
    fresh = new_secret()
    rotated = await db.execute(
        _ROTATE,
        {
            "id": session_id,
            "token_hash": digest(token),
            "fresh": digest(fresh),
            "grace": settings.session_rotate_grace_seconds,
            "rotate_hours": settings.session_rotate_hours,
        },
    )
    return fresh if rotated.first() is not None else None


async def revoke(db: AsyncSession, session_id: str, reason: str) -> bool:
    return (await db.execute(_REVOKE, {"id": session_id, "reason": reason})).first() is not None


async def revoke_own(db: AsyncSession, user_id: str, session_id: str) -> None:
    """Revoke one of the user's own live sessions. Raises NotFound for anyone else's, as if it did not exist."""
    row = await db.execute(_REVOKE_OWN, {"id": session_id, "user_id": user_id, "reason": LOGOUT})
    if row.first() is None:
        raise NotFound()


async def revoke_all(db: AsyncSession, user_id: str, reason: str, *, keep: str | None = None) -> int:
    """Revoke every session of the user except `keep`; returns how many."""
    rows = await db.execute(_REVOKE_ALL, {"user_id": user_id, "reason": reason, "keep": keep})
    return len(rows.all())


async def live(db: AsyncSession, user_id: str, settings: IdentitySettings) -> list[SessionRecord]:
    rows = await db.execute(_LIVE, {"user_id": user_id, "idle_days": settings.session_idle_days})
    return [SessionRecord.model_validate(row) for row in rows]


async def get(db: AsyncSession, session_id: str) -> SessionRecord:
    return SessionRecord.model_validate((await db.execute(_ONE, {"id": session_id})).one())


async def created_recently(db: AsyncSession, session_id: str, minutes: int) -> bool:
    return bool((await db.execute(_CREATED_RECENTLY, {"id": session_id, "minutes": minutes})).scalar())


async def switch(db: AsyncSession, session_id: str, org_id: str | None) -> None:
    await db.execute(_SWITCH, {"id": session_id, "org_id": org_id})


async def leave_org(db: AsyncSession, user_id: str, org_id: str) -> None:
    """A removed member's sessions stop pointing at the org they left."""
    await db.execute(_LEAVE_ORG, {"user_id": user_id, "org_id": org_id})
