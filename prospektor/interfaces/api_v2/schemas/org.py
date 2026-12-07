"""Shapes of the organisation, member and invitation endpoints."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

from prospektor.interfaces.api_v2.schemas.auth import Body, Country, Email, OrgName, Password, Role, Secret


class OrgCreate(Body):
    name: OrgName
    country: Country | None = None
    accept_terms: bool


class OrgSettingsPatch(Body):
    include_personal_default: bool | None = None
    # 30 to 730 days.
    lead_retention_days: Annotated[int, Field(ge=30, le=730)] | None = None
    # An org may lower its own cap, not raise it past the platform default.
    max_running_searches: Annotated[int, Field(ge=1, le=3)] | None = None
    distance_unit: Literal["km", "mi"] | None = None


class OrgPatch(Body):
    name: OrgName | None = None
    country: Country | None = None
    settings: OrgSettingsPatch | None = None


class OrgDelete(Body):
    current_password: Password
    confirm_name: str


class OrgDeleted(BaseModel):
    purge_after: datetime


class Member(BaseModel):
    user_id: str
    email: str
    name: str
    role: Role
    joined_at: datetime
    last_login_at: datetime | None


class MemberPage(BaseModel):
    data: list[Member]
    next_cursor: str | None = None


class RolePatch(Body):
    role: Role
    # Needed to grant or remove `owner` unless the session is newer than 15 minutes.
    current_password: Password | None = None


class InvitationCreate(Body):
    email: Email
    role: Role


class Invitation(BaseModel):
    id: str
    email: str
    role: Role
    invited_by: str | None
    created_at: datetime
    expires_at: datetime


class InvitationCreated(Invitation):
    # Shown once: only the hash of the link's token is stored.
    accept_url: str


class InvitationList(BaseModel):
    data: list[Invitation]


class InvitationLookup(Body):
    token: Secret


class InvitationOffer(BaseModel):
    org_name: str
    role: Role
    email: str
    expires_at: datetime


class AuditEntry(BaseModel):
    id: int
    at: datetime
    actor_type: str
    actor_id: str | None
    action: str
    target_type: str | None
    target_id: str | None
    ip: str | None
    meta: dict[str, Any]


class AuditPage(BaseModel):
    data: list[AuditEntry]
    next_cursor: str | None = None
