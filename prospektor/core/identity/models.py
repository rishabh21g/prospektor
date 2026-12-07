"""The shapes the account services hand out. No password hash, token or key secret is in any of them."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from prospektor.core.audit import Actor
from prospektor.core.principal import Role

DEFAULT_LEAD_RETENTION_DAYS = 365
DEFAULT_MAX_RUNNING_SEARCHES = 3


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, from_attributes=True)


class Client(_View):
    """Where a request came from. `subject` is what address-keyed throttles count (IPv6 by /64)."""

    address: str | None = None
    subject: str = "unknown"
    user_agent: str | None = None
    request_id: str | None = None

    def actor(self, user_id: str | None = None, org_id: str | None = None) -> Actor:
        return Actor(
            actor_type="user" if user_id else "system",
            actor_id=user_id,
            org_id=org_id,
            ip=self.address,
            user_agent=self.user_agent,
            request_id=self.request_id,
        )


class User(_View):
    id: str
    email: str
    name: str
    email_verified: bool
    created_at: datetime


class OrgSettings(_View):
    include_personal_default: bool = False
    lead_retention_days: int = DEFAULT_LEAD_RETENTION_DAYS
    max_running_searches: int = DEFAULT_MAX_RUNNING_SEARCHES
    distance_unit: Literal["km", "mi"] = "km"


class Organisation(_View):
    id: str
    name: str
    country: str | None
    settings: OrgSettings
    created_at: datetime


class MembershipOf(_View):
    org_id: str
    org_name: str
    role: Role


class SessionRecord(_View):
    id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    ip: str | None = None
    user_agent: str | None = None


class SessionInfo(_View):
    """The API's `SessionInfo`, less the CSRF token, which the API derives from its secret."""

    user: User
    org: Organisation | None
    role: Role | None
    memberships: list[MembershipOf]
    session: SessionRecord


class SignedIn(_View):
    """A new session. `token` is the cookie value: shown to the browser once, stored hashed."""

    token: str
    session_id: str
    user_id: str
    org_id: str | None


class Member(_View):
    user_id: str
    email: str
    name: str
    role: Role
    joined_at: datetime
    last_login_at: datetime | None


class Invitation(_View):
    id: str
    email: str
    role: Role
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


class InvitationOffer(_View):
    """What the invitation page shows before anyone signs in."""

    org_name: str
    role: Role
    email: str
    expires_at: datetime


class ApiKey(_View):
    id: str
    hint: str
    label: str
    scopes: list[str]
    created_by: str | None
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None


class AuditEntry(_View):
    id: int
    at: datetime
    actor_type: str
    actor_id: str | None
    action: str
    target_type: str | None
    target_id: str | None
    ip: str | None
    meta: dict[str, Any]
