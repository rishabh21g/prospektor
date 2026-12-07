"""Shapes of the API-key endpoints."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from prospektor.interfaces.api_v2.schemas.auth import Body, Password

Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=120)]
KeyScope = Literal["read", "write", "enrich"]


class ApiKeyCreate(Body):
    label: Label
    scopes: Annotated[list[KeyScope], Field(min_length=1, max_length=3)] = ["read", "write"]
    expires_at: AwareDatetime | None = None
    # Needed unless the session is newer than 15 minutes.
    current_password: Password | None = None


class ApiKeyPatch(Body):
    label: Label


class ApiKey(BaseModel):
    id: str
    hint: str
    label: str
    scopes: list[str]
    created_by: str | None
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None


class ApiKeyCreated(ApiKey):
    # The only time the key itself is returned.
    secret: str


class ApiKeyList(BaseModel):
    data: list[ApiKey]
