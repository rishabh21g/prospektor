"""`audit_log` writes: who did what, when, from where, in the caller's transaction.

The row commits or rolls back with the change it describes. `meta` holds counts and ids only.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.db import models

ActorType = Literal["user", "api_key", "operator", "system"]

_AUDIT = models.AuditLogEntry.__table__
_SECRET_WORDS = ("password", "token", "secret", "authorization", "api_key", "credential", "cookie")


@dataclass(frozen=True)
class Actor:
    """Who is acting and from where. `org_id` is None before an organisation is known (a failed sign-in)."""

    actor_type: ActorType
    actor_id: str | None = None
    org_id: str | None = None
    ip: str | None = None
    user_agent: str | None = None
    request_id: str | None = None


def _checked(meta: Mapping[str, Any] | None) -> dict[str, Any]:
    meta = dict(meta or {})
    named = sorted(key for key in meta if any(word in key.lower() for word in _SECRET_WORDS))
    if named:
        raise ValueError(f"Audit meta must not carry secrets: {named}")
    return meta


async def audit(
    session: AsyncSession,
    actor: Actor,
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | None = None,
    meta: Mapping[str, Any] | None = None,
) -> None:
    """Add one row, e.g. `audit(session, actor, "api_key.revoked", target_type="api_key", target_id=key_id)`."""
    await session.execute(
        insert(_AUDIT).values(
            org_id=actor.org_id,
            actor_type=actor.actor_type,
            actor_id=actor.actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            ip=actor.ip,
            user_agent=actor.user_agent,
            request_id=actor.request_id,
            meta=_checked(meta),
        )
    )
