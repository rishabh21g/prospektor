"""The seam between the framework and a vendor: the protocol and what crosses it.

A provider talks to its vendor and nothing else: no database, no Redis. The pipeline hands it an
authenticated client and takes back one result per record.
"""

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict

ObjectKind = Literal["company", "contact", "row"]
WritePolicy = Literal["always", "first_push_only"]

# The shared error vocabulary: what the dashboard explains without knowing the vendor.
ErrorCode = Literal[
    "auth_expired", "missing_scope", "rate_limited", "quota_exhausted", "invalid_value",
    "missing_required", "duplicate_conflict", "not_found", "target_error", "network",
]  # fmt: skip


class Capability(StrEnum):
    PUSH = "push"
    ENRICH = "enrich"
    INBOUND_WEBHOOK = "inbound"
    PULL = "pull"


class ProviderError(Exception):
    """A call that failed as a whole. `bisectable`: one record of the batch may be the cause.
    `unsent`: the request never left, or the target refused it before reading it, so every record
    of the call may be sent again without a duplicate."""

    def __init__(
        self, code: ErrorCode, message: str, *, retry_after: float | None = None, bisectable: bool = False,
        unsent: bool = False,
    ) -> None:  # fmt: skip
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after
        self.bisectable = bisectable
        self.unsent = unsent


class WebhookRejected(Exception):
    """A webhook whose signature or timestamp does not hold. Answered `401`, never retried."""


class AuthSpec(BaseModel, frozen=True):
    kind: Literal["oauth2", "api_key", "webhook_url"]
    authorize_url: str | None = None
    scopes: tuple[str, ...] = ()
    optional_scopes: tuple[str, ...] = ()
    # Scopes the daily poll needs: a connection without them is not polled.
    pull_scopes: tuple[str, ...] = ()
    needs_acknowledgement: bool = False
    # The statement a customer accepts to connect this way, and its version.
    acknowledgement_version: str | None = None
    acknowledgement_text: str | None = None


class RateLimit(BaseModel, frozen=True):
    bucket: str
    max_requests: int
    window_seconds: int
    rolling: bool = False


class ObjectSpec(BaseModel, frozen=True):
    kind: ObjectKind
    batch_size: int
    supports_upsert: bool


class Credentials(BaseModel):
    """What is sealed into `connections.credentials_enc`, plus the expiry kept beside it."""

    access_token: str | None = None
    refresh_token: str | None = None
    token_type: str | None = None
    api_key: str | None = None
    webhook_url: str | None = None
    auth_header: str | None = None
    auth_token: str | None = None
    expires_at: datetime | None = None

    def sealed(self) -> dict[str, str]:
        return self.model_dump(exclude={"expires_at"}, exclude_none=True)


class AccountInfo(BaseModel, frozen=True):
    id: str
    name: str | None = None
    scopes: tuple[str, ...] = ()


class MappingRule(BaseModel):
    """One row of `field_mappings`: a target field fed by a source field or by a constant."""

    object_kind: ObjectKind
    target_field: str
    target_label: str | None = None
    target_type: str = "string"
    source_field: str | None = None
    constant_value: str | None = None
    transform: str = "none"
    write_policy: WritePolicy = "always"
    create_in_target: bool = False
    enabled: bool = True
    options: tuple[str, ...] = ()  # the values of an enum field `prepare()` creates


class TargetField(BaseModel, frozen=True):
    name: str
    label: str
    type: str
    custom: bool = False
    read_only: bool = False
    required: bool = False
    options: tuple[str, ...] | None = None  # the values of an enum field


class OutRecord(BaseModel, frozen=True):
    """One object to write. `own_payload` is what may be written to a record we did not create."""

    record_key: str
    object_key: str = ""
    payload: dict[str, Any]
    own_payload: dict[str, Any] = {}
    # The target's id of this record when an earlier push wrote it, and of the company a contact
    # belongs to: for a target that only creates, and links a contact as it creates it.
    linked_id: str | None = None
    parent_id: str | None = None


class ItemResult(BaseModel, frozen=True):
    # `unknown`: sent, and no answer. Only a target with no upsert key reports it.
    status: Literal["created", "updated", "unchanged", "failed", "unknown"]
    external_id: str | None = None
    external_url: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool | None = None


class LinkPair(BaseModel, frozen=True):
    contact_id: str
    company_id: str


class InboundEvent(BaseModel, frozen=True):
    event_id: str
    account_id: str
    kind: Literal["unsubscribe", "privacy_deletion", "deletion", "merge"]
    object_kind: Literal["company", "contact"]
    external_id: str
    merged_into: str | None = None
    occurred_at: datetime | None = None


class Pushed(BaseModel, frozen=True):
    """A record Prospektor wrote, as the target knows it: what a poll asks about."""

    external_id: str
    object_key: str  # the email of a contact


class Ctx(BaseModel):
    """What a provider is given for one call: an authenticated client and the connection's own settings."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    http: httpx.AsyncClient
    account_id: str | None = None
    settings: dict[str, Any] = {}


class Provider(Protocol):
    name: str
    auth: AuthSpec
    capabilities: frozenset[Capability]
    limits: tuple[RateLimit, ...]
    objects: tuple[ObjectSpec, ...]  # in push order

    def authorize_url(self, state: str, redirect_uri: str) -> str: ...
    def client(self, creds: Credentials) -> httpx.AsyncClient: ...
    async def exchange_code(self, code: str, redirect_uri: str) -> Credentials: ...
    async def validate(self, creds: Credentials) -> AccountInfo: ...
    async def refresh(self, creds: Credentials) -> Credentials: ...
    async def revoke(self, creds: Credentials) -> None: ...

    def default_mapping(self) -> list[MappingRule]: ...
    async def describe_fields(self, ctx: Ctx, kind: ObjectKind) -> list[TargetField]: ...
    async def prepare(self, ctx: Ctx, mapping: list[MappingRule]) -> None: ...

    async def push(self, ctx: Ctx, kind: ObjectKind, records: list[OutRecord]) -> list[ItemResult]: ...
    async def link(self, ctx: Ctx, pairs: list[LinkPair]) -> list[ItemResult]: ...

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, url: str) -> list[InboundEvent]: ...
    async def pull_events(self, ctx: Ctx, contacts: list[Pushed]) -> list[InboundEvent]: ...


def submissions_left(provider: Any, settings: Mapping[str, Any] | None) -> int | None:
    """How many more records a connection may be sent, for a target that caps them.
    None for a target with no cap: most have none, so the method is optional."""
    left = getattr(provider, "submissions_left", None)
    return left(settings or {}) if left is not None else None


def pasted_auth(provider: Any) -> AuthSpec | None:
    """How this provider takes a pasted secret, if it does: its own kind of credential, or a second
    mode beside OAuth (`key_auth`). None for a provider that only signs in at the vendor."""
    if provider.auth.kind != "oauth2":
        return provider.auth
    return getattr(provider, "key_auth", None)
