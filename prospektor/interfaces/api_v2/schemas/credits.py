"""Shapes of the credit and usage endpoints."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Costs(BaseModel):
    per_lead: int
    per_scored_lead: int
    per_verified_email: int
    per_found_email: int
    per_enrich: int
    per_draft: int
    paid_calls: dict[str, int]
    # Every cost is a placeholder until pricing is decided.
    placeholder: Literal[True] = True


class CreditBalance(BaseModel):
    balance: int
    reserved: int
    costs: Costs


class LedgerActor(BaseModel):
    type: str
    id: str | None = None


class LedgerEntry(BaseModel):
    id: int
    delta: int
    kind: str
    metric: str | None = None
    source: str | None = None
    units: int | None = None
    unit_cost: int | None = None
    search_id: str | None = None
    ref_type: str | None = None
    ref_id: str | None = None
    reason: str
    actor: LedgerActor
    created_at: datetime


class LedgerPage(BaseModel):
    data: list[LedgerEntry]
    next_cursor: str | None = None


class UsageRow(BaseModel):
    day: date | None = None
    month: str | None = None
    metric: str
    source: str | None = None
    key_owner: str | None = None
    api_key_id: str | None = None
    value: int
    est_cost_usd: float


class Usage(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    first: date = Field(serialization_alias="from")
    to: date
    data: list[UsageRow]


class LimitClass(BaseModel):
    name: str
    per: Literal["org", "key", "user", "ip"]
    rate_per_min: float
    burst: int


class Limits(BaseModel):
    classes: list[LimitClass]
    max_running_searches: int
    running_searches: int
