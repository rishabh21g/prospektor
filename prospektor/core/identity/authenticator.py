"""The `Authenticator` the API's middleware calls (core/principal.py): a cookie or a key to a `Principal`."""

from typing import Any

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from prospektor.core.audit import Actor, audit
from prospektor.core.identity import api_keys, sessions
from prospektor.core.identity.settings import IdentitySettings
from prospektor.core.principal import Principal

MAX_COOKIE_CHARS = 200


class SessionCheck(BaseModel, frozen=True):
    """A cookie looked up. `fresh_token` is set when the session rotated: the browser must be sent it."""

    principal: Principal | None = None
    fresh_token: str | None = None
    seconds_left: int = 0


def _decide(row: Any) -> str:
    """`ok`, `reuse` (a rotated-out token used after its grace: it was copied) or `dead`."""
    if row is None or row.revoked or row.expired or row.idle or row.disabled:
        return "dead"
    if not row.current and row.grace_over:
        return "reuse"
    return "ok"


class IdentityAuthenticator:
    """Each look-up opens its own short transaction; none of these tables has a tenant policy."""

    def __init__(self, db_sessions: async_sessionmaker[AsyncSession], settings: IdentitySettings):
        self._sessions = db_sessions
        self._settings = settings

    async def session(self, cookie_value: str) -> Principal | None:
        """The protocol's look-up. It never rotates: a caller with no response to carry the new token."""
        return (await self.check_session(cookie_value, rotate=False)).principal

    async def check_session(self, cookie_value: str, *, rotate: bool = True) -> SessionCheck:
        if not cookie_value or len(cookie_value) > MAX_COOKIE_CHARS:
            return SessionCheck()
        async with self._sessions() as db, db.begin():
            row = await sessions.find(db, cookie_value, self._settings)
            verdict = _decide(row)
            if verdict == "reuse":
                if await sessions.revoke(db, row.id, sessions.REUSE):
                    actor = Actor(actor_type="system", org_id=row.org_id)
                    await audit(db, actor, "auth.session.reuse_detected", target_type="session", target_id=row.id)
            if verdict != "ok":
                return SessionCheck()
            if row.touch_due:
                await sessions.touch(db, row.id)
            fresh = None
            if rotate and row.current and row.rotation_due:
                fresh = await sessions.rotate(db, row.id, cookie_value, self._settings)
        principal = Principal(
            kind="user",
            user_id=row.user_id,
            session_id=row.id,
            # A membership that is gone leaves the user signed in with no active organisation.
            org_id=row.org_id if row.role else None,
            role=row.role,
        )
        return SessionCheck(principal=principal, fresh_token=fresh, seconds_left=row.seconds_left)

    async def api_key(self, token: str) -> Principal | None:
        if not api_keys.looks_like_key(token):
            return None
        async with self._sessions() as db, db.begin():
            row = await api_keys.authenticate(db, token)
        if row is None:
            return None
        return Principal(kind="api_key", org_id=row.org_id, key_id=row.id, scopes=frozenset(row.scopes))
