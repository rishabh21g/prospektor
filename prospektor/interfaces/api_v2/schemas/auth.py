"""Shapes of the auth and account endpoints. Unknown request fields are refused."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints

Role = Literal["owner", "admin", "member"]
Email = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]
# Longer than any password the rules accept; the rules give the precise answer.
Password = Annotated[str, StringConstraints(min_length=1, max_length=1024)]
Secret = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
OrgName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Country = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignUpBody(Body):
    email: Email
    password: Password
    name: Name = ""
    org_name: OrgName | None = None
    country: Country | None = None
    accept_terms: bool
    invitation_token: Secret | None = None
    claim_api_key: Secret | None = None


class LoginBody(Body):
    email: Email
    password: Password


class SwitchOrgBody(Body):
    org_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]


class ForgotBody(Body):
    email: Email


class ResetBody(Body):
    token: Secret
    password: Password


class ChangePasswordBody(Body):
    current_password: Password
    new_password: Password


class TokenBody(Body):
    token: Secret


class PasswordBody(Body):
    current_password: Password


class AccountPatch(Body):
    name: Name | None = None


class Empty(BaseModel):
    pass


class User(BaseModel):
    id: str
    email: str
    name: str
    email_verified: bool
    created_at: datetime


class OrgSettings(BaseModel):
    include_personal_default: bool
    lead_retention_days: int
    max_running_searches: int
    distance_unit: Literal["km", "mi"]


class Org(BaseModel):
    id: str
    name: str
    country: str | None
    settings: OrgSettings
    created_at: datetime


class MembershipOf(BaseModel):
    org_id: str
    org_name: str
    role: Role


class SessionRef(BaseModel):
    id: str
    created_at: datetime
    expires_at: datetime


class SessionInfo(BaseModel):
    user: User
    org: Org | None
    role: Role | None
    memberships: list[MembershipOf]
    session: SessionRef
    csrf_token: str
    # Shows the dashboard's admin section; `/admin/*` checks the list itself.
    is_platform_admin: bool


class SessionEntry(BaseModel):
    id: str
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    ip: str | None
    user_agent: str | None
    current: bool


class SessionList(BaseModel):
    data: list[SessionEntry]


class MeActor(BaseModel):
    type: Literal["user", "api_key"]
    id: str
    role: Role | None = None
    scopes: list[str] | None = None


class Costs(BaseModel):
    per_lead: int
    per_scored_lead: int
    per_verified_email: int
    per_found_email: int
    per_enrich: int
    per_draft: int
    paid_calls: dict[str, int]
    placeholder: Literal[True] = True


class Me(BaseModel):
    org_id: str
    org_name: str
    balance: int
    reserved: int
    costs: Costs
    actor: MeActor
