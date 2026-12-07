"""Shapes of the suppression endpoints."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Value = Annotated[str, StringConstraints(max_length=400)]
Reason = Annotated[str, StringConstraints(max_length=500)]
Kind = Literal["email", "domain"]
Origin = Literal["manual", "import", "lead_action", "integration", "operator"]


class SuppressionEntry(BaseModel):
    id: int
    kind: Kind
    # Only the hash is stored, so the value cannot be read back.
    value: None = None
    value_hash: str
    reason: str | None
    origin: str
    provider: str | None
    source_ref: str | None
    created_by: str | None
    created_at: datetime


class NewValue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Value
    reason: Reason | None = None


class AddEntries(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entries: list[NewValue] = Field(min_length=1, max_length=1000)


class Invalid(BaseModel):
    value: str
    error: str


class Added(BaseModel):
    added: int
    already_present: int
    invalid: list[Invalid]


class InvalidLine(BaseModel):
    line: int
    value: str
    error: str


class Imported(BaseModel):
    added: int
    already_present: int
    invalid_count: int
    invalid_sample: list[InvalidLine]


class CheckValues(BaseModel):
    model_config = ConfigDict(extra="forbid")

    values: list[Value] = Field(min_length=1, max_length=1000)


class CheckResult(BaseModel):
    value: str
    kind: str | None
    blocked: bool
    by: Literal["org", "global"] | None


class Checked(BaseModel):
    results: list[CheckResult]


class RemovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: Value
    contact_email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=320)]
    note: Annotated[str, StringConstraints(max_length=2000)] | None = None


class RemovalConfirm(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: Annotated[str, StringConstraints(min_length=1, max_length=400)]


class Accepted(BaseModel):
    """`202 {}`: the same answer whatever was sent."""
