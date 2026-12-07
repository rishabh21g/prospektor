"""Shapes of the integration endpoints."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from prospektor.storage.lead_selection import Selection

ObjectKind = Literal["company", "contact", "row"]
ContactPolicy = Literal["role_contact", "all_emails", "company_only", "row_per_email"]


class SecretField(BaseModel):
    name: str
    label: str
    secret: bool


class Acknowledgement(BaseModel):
    version: str
    text: str


class Provider(BaseModel):
    name: str
    label: str
    auth_kinds: list[Literal["oauth2", "api_key", "webhook_url"]]
    capabilities: list[Literal["push", "enrich", "inbound"]]
    secret_fields: list[SecretField]
    acknowledgement: Acknowledgement | None


class Providers(BaseModel):
    data: list[Provider]


class Connection(BaseModel):
    id: str
    provider: str
    label: str
    auth_kind: str
    status: Literal["active", "needs_reauth", "disconnected"]
    capabilities: list[str]
    external_account_id: str | None
    external_account_name: str | None
    scopes: list[str]
    credentials_hint: str | None
    settings: dict[str, Any]
    last_validated_at: datetime | None
    last_used_at: datetime | None
    last_error_code: str | None
    last_error_at: datetime | None
    created_by: str | None
    created_at: datetime
    disconnected_at: datetime | None


class Connections(BaseModel):
    data: list[Connection]


class ConnectionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_policy: ContactPolicy | None = None
    # The customer's Apollo plan: which row of Apollo's request limits a push stays inside.
    plan: Literal["free", "basic", "professional", "organization"] | None = None
    # A capped webhook target: posts a second, and "this table deletes its rows, so it has no cap".
    rate_per_second: float | None = Field(default=None, gt=0, le=10)
    auto_delete: bool | None = None


class ConnectionCreate(BaseModel):
    """A pasted key or webhook URL. `secret` holds the fields the provider's kind of credential has."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=120)
    secret: dict[str, str]
    settings: ConnectionSettings | None = None
    acknowledgement_version: str | None = Field(default=None, min_length=1, max_length=60)
    send_test: bool = False


class ConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, min_length=1, max_length=120)
    settings: ConnectionSettings | None = None
    # A pasted key or URL. An OAuth connection is reconnected instead.
    secret: dict[str, str] | None = None


class ConnectionDelete(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purge_data: bool = False


class ConnectionTest(BaseModel):
    ok: bool
    message: str
    checked_at: datetime


class Mapping(BaseModel):
    model_config = ConfigDict(extra="forbid")

    object_kind: ObjectKind
    target_field: str = Field(min_length=1, max_length=120)
    target_label: str | None = Field(default=None, max_length=200)
    target_type: str | None = Field(default=None, max_length=40)
    source_field: str | None = Field(default=None, max_length=60)
    constant_value: str | None = Field(default=None, max_length=500)
    transform: str = Field(default="none", max_length=40)
    write_policy: Literal["always", "first_push_only"] = "always"
    create_in_target: bool = False
    enabled: bool = True
    is_default: bool = False
    position: int = 0


class TargetField(BaseModel):
    name: str
    label: str
    type: str
    required: bool
    custom: bool
    options: list[str] | None


class TargetFields(BaseModel):
    data: list[TargetField]


class SourceField(BaseModel):
    name: str
    label: str


class Mappings(BaseModel):
    data: list[Mapping]


class MappingsWithSources(Mappings):
    source_fields: list[SourceField]


class MappingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mappings: list[Mapping] = Field(max_length=200)


class PushOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_policy: ContactPolicy | None = None
    # Send again what an append-only target was sent before and has changed since.
    resend: bool | None = None
    # Send the first N leads of the selection only.
    limit: int | None = Field(default=None, ge=1)


class PushCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selection: Selection
    options: PushOptions | None = None


class PushPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selection: Selection
    limit: int = Field(default=3, ge=1, le=10)


class SkippedCount(BaseModel):
    reason: str
    count: int


class PreviewRecord(BaseModel):
    lead_id: str
    object_kind: str
    payload: dict[str, Any]


class PushPreview(BaseModel):
    total: int
    will_send: int
    skipped: list[SkippedCount]
    records: list[PreviewRecord]
    notices: list[str]


class SyncRun(BaseModel):
    id: str
    connection_id: str
    provider: str
    kind: Literal["push", "enrich", "pull"]
    trigger: str
    status: Literal["queued", "running", "paused", "succeeded", "partial", "failed", "cancelled"]
    search_id: str | None
    list_id: str | None
    parent_run_id: str | None
    total_items: int
    created_count: int
    updated_count: int
    unchanged_count: int
    skipped_count: int
    failed_count: int
    batches_total: int
    batches_done: int
    provider_credits: float
    error_code: str | None
    error_message: str | None
    created_by: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class SyncItem(BaseModel):
    id: int
    lead_id: str | None
    lead_name: str | None
    record_key: str
    object_kind: str
    object_key: str
    status: Literal["pending", "sending", "created", "updated", "unchanged", "skipped", "failed", "unknown"]
    external_id: str | None
    external_url: str | None
    error_code: str | None
    error_message: str | None
    error_detail: dict[str, Any] | None
    retryable: bool | None
    provider_credits: float
    updated_at: datetime
