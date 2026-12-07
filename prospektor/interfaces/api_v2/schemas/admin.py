"""Shapes of the platform admin endpoints."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from prospektor.interfaces.api_v2.schemas.auth import Body, MembershipOf

Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=200)]


class AdminUser(BaseModel):
    id: str
    email: str
    name: str
    email_verified: bool
    disabled: bool
    created_at: datetime
    last_login_at: datetime | None
    memberships: list[MembershipOf]


class AdminUserPage(BaseModel):
    data: list[AdminUser]
    next_cursor: str | None = None


class AdminOrg(BaseModel):
    id: str
    name: str
    country: str | None
    created_at: datetime
    balance: int
    reserved: int
    members: int
    searches: int


class AdminOrgPage(BaseModel):
    data: list[AdminOrg]
    next_cursor: str | None = None


class ResetLink(BaseModel):
    """`url` is a secret for one hour: it is shown once and stored nowhere."""

    url: str
    expires_at: datetime


class GrantBody(Body):
    # The deployment's cap (`PROSPEKTOR_PLATFORM_ADMIN_MAX_GRANT`) is checked by the route.
    amount: Annotated[int, Field(gt=0)]
    reason: Reason
