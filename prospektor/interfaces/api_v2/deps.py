"""FastAPI dependencies: who is calling, what they may do, and the request's database session.

The access rule of each route is a dependency declared on it, so the access column of API v2 is
visible in code: `require_role` (session only), `require_scope` and `require_access` (session or key).
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from ipaddress import ip_address
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from prospektor.core.audit import Actor
from prospektor.core.principal import Authenticator, OrgContext, Principal, Role, Scope
from prospektor.db.engine import set_org
from prospektor.interfaces.api_v2.errors import ApiError, unauthenticated
from prospektor.interfaces.api_v2.resources import Resources
from prospektor.interfaces.api_v2.settings import ApiSettings

__all__ = [
    "Access",
    "Actor",
    "AuditActor",
    "Authenticator",
    "CurrentPrincipal",
    "DbSession",
    "Org",
    "OrgContext",
    "Principal",
    "access_of",
    "audit_actor",
    "current_principal",
    "db_session",
    "get_resources",
    "get_settings",
    "optional_principal",
    "org_context",
    "require_access",
    "require_role",
    "require_scope",
    "require_session",
]


def get_resources(request: Request) -> Resources:
    return request.app.state.resources


def get_settings(request: Request) -> ApiSettings:
    return request.app.state.resources.settings


def optional_principal(request: Request) -> Principal | None:
    return getattr(request.state, "principal", None)


def current_principal(request: Request) -> Principal:
    principal = optional_principal(request)
    if principal is None:
        raise unauthenticated()
    return principal


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


@dataclass(frozen=True)
class Access:
    """One row of the access column: `role` for sessions, `scope` for keys; no scope means session only."""

    role: Role | None = None
    scope: Scope | None = None

    @property
    def session_only(self) -> bool:
        return self.scope is None


def _check(principal: Principal, access: Access) -> None:
    if principal.kind == "api_key":
        if access.scope is None:
            raise ApiError(403, "session_required", "This endpoint needs a signed-in user, not an API key.")
        if access.scope not in principal.scopes:
            raise ApiError(
                403,
                "insufficient_scope",
                f"This API key lacks the `{access.scope}` scope.",
                details={"required": access.scope},
            )
        return
    if access.role is None:
        return
    if principal.org_id is None or principal.role is None:
        raise ApiError(403, "no_active_org", "Choose or create an organisation first.")
    if not principal.has_role(access.role):
        raise ApiError(403, "forbidden", f"This needs the `{access.role}` role.", details={"required": access.role})


def _dependency(access: Access) -> Callable[[Principal], Principal]:
    def allowed(principal: CurrentPrincipal) -> Principal:
        _check(principal, access)
        return principal

    allowed.access = access  # type: ignore[attr-defined]
    return allowed


def require_session() -> Callable[[Principal], Principal]:
    """`S`, access "any": a signed-in user in any role, with or without an active organisation."""
    return _dependency(Access())


def require_role(role: Role) -> Callable[[Principal], Principal]:
    """`S` with a lowest role. A key is answered `403 session_required`."""
    return _dependency(Access(role=role))


def require_owner(action: str) -> Callable[[Principal], Principal]:
    """`S`, access "owner", for an act only an owner may take: anyone else hears `403 owner_required`."""
    access = Access(role="owner")

    def allowed(principal: CurrentPrincipal) -> Principal:
        if principal.kind == "user" and principal.role is not None and not principal.has_role("owner"):
            raise ApiError(
                403, "owner_required", "Only an organisation owner can do this.", details={"action": action}
            )
        _check(principal, access)
        return principal

    allowed.access = access  # type: ignore[attr-defined]
    return allowed


def require_access(role: Role, scope: Scope) -> Callable[[Principal], Principal]:
    """`S·K`: a session with at least `role`, or a key holding `scope`."""
    return _dependency(Access(role=role, scope=scope))


def require_scope(scope: Scope) -> Callable[[Principal], Principal]:
    """`S·K` with "member / scope": the common case."""
    return require_access("member", scope)


def access_of(dependency: Callable[..., object]) -> Access | None:
    """The rule a dependency enforces: what the access-matrix test reads from each route."""
    return getattr(dependency, "access", None)


def org_context(principal: CurrentPrincipal) -> OrgContext:
    if principal.org_id is None:
        raise ApiError(403, "no_active_org", "Choose or create an organisation first.")
    return OrgContext(org_id=principal.org_id, actor_type=principal.kind, actor_id=principal.actor_id)


Org = Annotated[OrgContext, Depends(org_context)]


def audit_actor(request: Request) -> Actor:
    """The actor of this request for `core.audit.audit`; anonymous requests act as `system` with no id."""
    principal = optional_principal(request)
    address = getattr(request.state, "client_addr", None)
    try:
        ip = str(ip_address(address)) if address else None
    except ValueError:
        ip = None
    return Actor(
        actor_type=principal.kind if principal else "system",
        actor_id=principal.actor_id if principal else None,
        org_id=principal.org_id if principal else None,
        ip=ip,
        user_agent=(request.headers.get("user-agent") or "")[:400] or None,
        request_id=getattr(request.state, "request_id", None),
    )


AuditActor = Annotated[Actor, Depends(audit_actor)]


async def db_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session and one transaction per request, scoped to the caller's org for row-level security.

    Commits when the handler returns, before the response leaves, and rolls back when it raises.
    The session is this request's alone: work fanned out to other tasks opens its own.
    """
    principal = optional_principal(request)
    async with get_resources(request).sessions() as session, session.begin():
        if principal is not None and principal.org_id is not None:
            await set_org(session, principal.org_id)
        yield session


# Function scope: the transaction ends before the response is sent, so a failed commit is a 500.
DbSession = Annotated[AsyncSession, Depends(db_session, scope="function")]
