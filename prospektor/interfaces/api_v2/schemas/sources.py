"""Shapes of the source endpoints."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class CredentialField(BaseModel):
    name: str
    label: str
    secret: bool


class SourceConnection(BaseModel):
    """The org's key for the source. Only `hint`, its last four characters, is ever returned."""

    id: str
    configured: bool
    status: Literal["active", "needs_reauth", "disconnected"]
    hint: str | None = None
    updated_at: datetime | None = None
    updated_by: str | None = None


class SourceAcknowledgement(BaseModel):
    required: bool
    version: str | None = None
    # The statement, then the sentence the owner accepts as its last paragraph. None while the source is unavailable.
    text: str | None = None
    current: bool
    acknowledged_at: datetime | None = None
    acknowledged_by: str | None = None


class SourceLicence(BaseModel):
    name: str
    url: str
    attribution: str | None = None
    resale: str


class Source(BaseModel):
    name: str
    label: str
    description: str
    kind: Literal["bulk", "live"]
    capabilities: list[str]
    countries: list[str] | None = None
    credential_scope: Literal["none", "platform", "org"]
    credential_fields: list[CredentialField]
    available: bool
    unavailable_reason: str | None = None
    default_enabled: bool
    enabled: bool
    settings: dict[str, Any]
    connection: SourceConnection | None = None
    acknowledgement: SourceAcknowledgement
    status: Literal["ok", "unconfigured", "error"]
    last_error: str | None = None
    licence: SourceLicence
    release: str | None = None
    last_refreshed_at: datetime | None = None


class Sources(BaseModel):
    data: list[Source]


class SourceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    settings: dict[str, Any] | None = None
    connection_id: str | None = None


class SourceCredentials(BaseModel):
    model_config = ConfigDict(extra="forbid")

    credentials: dict[str, str]


class SourceAcknowledge(BaseModel):
    model_config = ConfigDict(extra="forbid")

    accepted: bool
    acknowledgement_version: str


class SourceTest(BaseModel):
    ok: bool
    message: str
    checked_at: datetime


class SourcePurgeRun(BaseModel):
    id: str
    status: Literal["queued", "running", "done", "failed"]
    started_at: datetime
    finished_at: datetime | None = None
    deleted_values: int | None = None


class SourcePurgeState(BaseModel):
    tagged_values: int
    tagged_leads: int
    last_purge: SourcePurgeRun | None = None


class SourcePurgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: bool


class SourcePurgeAccepted(BaseModel):
    purge_id: str
