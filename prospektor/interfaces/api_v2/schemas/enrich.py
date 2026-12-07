"""Shapes of the single-record lookup."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from prospektor.interfaces.api_v2.schemas.leads import Contact


class EnrichRequest(BaseModel):
    """One business. `domain` or `website` says which; the rest refines, and is not yet used to match."""

    model_config = ConfigDict(extra="forbid")

    domain: str | None = Field(default=None, max_length=255)
    website: str | None = Field(default=None, max_length=2048)
    name: str | None = Field(default=None, max_length=300)
    address: str | None = Field(default=None, max_length=500)
    locality: str | None = Field(default=None, max_length=200)
    country: str | None = Field(default=None, min_length=2, max_length=2)
    verify: bool = False
    find_emails: bool = False
    include_personal: bool = False
    max_age_days: int = Field(default=30, ge=1, le=365)


class EnrichCompany(BaseModel):
    name: str | None = None
    domain: str | None = None
    website: str | None = None
    category: str | None = None
    address: str | None = None
    locality: str | None = None
    postcode: str | None = None
    region: str | None = None
    country: str | None = None
    lat: float | None = None
    lng: float | None = None
    socials: list[str] = []


class EnrichSource(BaseModel):
    source: str
    fetched_at: datetime


class EnrichResult(BaseModel):
    """Every key is in every answer, `null` or empty when unknown: a field path set up in Clay never breaks."""

    status: Literal["ok", "blocked", "not_found"]
    matched: bool
    company: EnrichCompany
    emails: list[Contact]
    phones: list[Contact]
    best_email: str | None
    best_phone: str | None
    crawl_status: str | None
    sources: list[EnrichSource]
    credits_charged: int
    cached: bool


class EnrichPending(BaseModel):
    """The crawl is still running: ask again after `retry_after` seconds."""

    status: Literal["pending"] = "pending"
    retry_after: int
