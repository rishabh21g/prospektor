"""Shapes of the search endpoints."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from prospektor.ai.outreach import DEFAULT_THRESHOLD, DEFAULT_TONE
from prospektor.pipeline.models import DEFAULT_MIN_CONFIDENCE


class SourceBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_calls: int | None = Field(default=None, ge=0)
    max_usd: float | None = Field(default=None, ge=0)


class SearchParams(BaseModel):
    """The body of submit and estimate. Unknown fields are refused."""

    model_config = ConfigDict(extra="forbid")

    category: str | None = Field(default=None, min_length=1, max_length=500)
    categories: list[str] | None = Field(default=None, min_length=1, max_length=50)
    region: str = Field(min_length=1, max_length=300)
    radius_km: float | None = Field(default=None, gt=0)
    sources: list[str] | None = None
    source_budgets: dict[str, SourceBudget] | None = None
    limit: int | None = Field(default=None, ge=1)
    crawl: bool = True
    browser: bool = False
    min_confidence: float = Field(default=DEFAULT_MIN_CONFIDENCE, ge=0, le=1)
    # None: the organisation's `include_personal_default`.
    include_personal: bool | None = None
    find_emails: bool = False
    icp: str | None = Field(default=None, max_length=4000)
    offer: str | None = Field(default=None, max_length=4000)
    tone: str = Field(default=DEFAULT_TONE, min_length=1, max_length=200)
    score_threshold: int = Field(default=DEFAULT_THRESHOLD, ge=0, le=100)
    verify: bool = False
    only_verified: bool = False
    name: str | None = Field(default=None, max_length=120)
    list_id: str | None = None
    budget: int | None = Field(default=None, ge=1)


class CancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keep_results: bool = True


class SearchActor(BaseModel):
    type: str
    id: str | None = None


class RegionOut(BaseModel):
    name: str
    lat: float
    lng: float
    radius_km: float | None = None
    bbox: list[float]


class Progress(BaseModel):
    stage: str
    message: str
    discovered: int | None = None
    leads: int | None = None
    with_website: int | None = None
    with_email: int | None = None
    with_phone: int | None = None
    crawl_total: int | None = None
    crawl_done: int | None = None
    crawl_cached: int | None = None
    verify_total: int | None = None
    verify_done: int | None = None
    score_total: int | None = None
    score_done: int | None = None


class CreditLine(BaseModel):
    metric: str
    units: int
    unit_cost: int
    credits: int


class SearchCredits(BaseModel):
    reserved: int
    claimed: int
    spent: int | None = None
    breakdown: list[CreditLine] | None = None


class Search(BaseModel):
    id: str
    status: str
    partial: bool
    name: str | None = None
    params: dict[str, Any]
    created_by: SearchActor
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    region: RegionOut | None = None
    progress: Progress
    summary: dict[str, Any] | None = None
    error: str | None = None
    error_code: str | None = None
    suggestions: list[str] = []
    credits: SearchCredits


class SearchPage(BaseModel):
    data: list[Search]
    next_cursor: str | None = None
    total: int | None = None


class EstimateRegion(BaseModel):
    name: str
    lat: float
    lng: float
    bbox: list[float]


class EstimateCategory(BaseModel):
    id: str
    label: str


class Candidates(BaseModel):
    total: int
    by_source: dict[str, int]
    exact: bool
    points: list[list[float]]


class LeadRange(BaseModel):
    low: int
    high: int


class CostLine(BaseModel):
    metric: str
    unit_cost: int


class EstimateCost(BaseModel):
    unit: int
    max: int | None = None
    breakdown: list[CostLine]


class ProviderCalls(BaseModel):
    source: str
    key_owner: Literal["platform", "customer"]
    calls: int
    est_cost_usd: float | None = None


class Estimate(BaseModel):
    region: EstimateRegion
    categories: list[EstimateCategory]
    # None when the count could not be made: no local data for the area, or not within the time limit.
    candidates: Candidates | None = None
    expected_leads: LeadRange | None = None
    cost: EstimateCost
    provider_calls: list[ProviderCalls] = []
    balance: int
    affordable_leads: int | None = None
    warnings: list[str] = []
