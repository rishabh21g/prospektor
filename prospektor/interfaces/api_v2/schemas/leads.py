"""Shapes of the lead endpoints."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from prospektor.core.models import MailProfile
from prospektor.storage.lead_reads import LeadFilter

__all__ = ["Activity", "BulkAction", "BulkResult", "Contact", "Lead", "LeadDetail", "LeadFilter", "LeadPage", "LeadSelection"]


class Contact(BaseModel):
    """One observation of a value. A value several sources supplied appears once per source."""

    value: str
    source: str
    page: str | None = None
    confirmed: bool = False
    kind: str | None = None
    mx: bool | None = None
    verification: str | None = None
    verified_at: datetime | None = None
    fetched_at: datetime | None = None
    key_owner: Literal["platform", "customer"] = "platform"


class LeadSource(BaseModel):
    source: str
    source_id: str | None = None
    fetched_at: datetime


class Lead(BaseModel):
    id: str
    search_id: str
    place_key: str
    list_ids: list[str] = []
    pushed_to: list[str] = []
    name: str
    category: str | None = None
    address: str | None = None
    locality: str | None = None
    postcode: str | None = None
    region: str | None = None
    country: str | None = None
    lat: float
    lng: float
    website: str | None = None
    domain: str | None = None
    phones: list[Contact] = []
    emails: list[Contact] = []
    socials: list[str] = []
    confidence: float
    sources: list[LeadSource] = []
    data_tags: list[str] = []
    crawl_status: str | None = None
    icp_score: int | None = None
    icp_reasons: list[str] | None = None
    icp_signals: dict[str, Any] | None = None
    mail: MailProfile | None = None
    outreach_angle: str | None = None
    outreach_opener: str | None = None
    created_at: datetime


class SearchRef(BaseModel):
    id: str
    name: str | None = None
    created_at: datetime


class ListRef(BaseModel):
    id: str
    name: str


class Push(BaseModel):
    connection_id: str
    provider: str
    object_kind: str
    status: str
    external_url: str | None = None
    error_message: str | None = None
    at: datetime


class Activity(BaseModel):
    searches: list[SearchRef] = []
    lists: list[ListRef] = []
    pushes: list[Push] = []


class LeadDetail(Lead):
    activity: Activity


class LeadPage(BaseModel):
    data: list[Lead]
    next_cursor: str | None = None
    total: int | None = None
    # On `GET /searches/{id}/leads` only: false while the search may still add or fill in rows.
    complete: bool | None = None


class LeadSelection(BaseModel):
    """`{ids}` or `{filter, exclude_ids?}`: "everything matching" is always sent as the filter."""

    model_config = ConfigDict(extra="forbid")

    ids: list[str] | None = Field(default=None, min_length=1)
    filter: LeadFilter | None = None
    exclude_ids: list[str] | None = None

    @model_validator(mode="after")
    def _one_form(self) -> "LeadSelection":
        if (self.ids is None) == (self.filter is None):
            raise ValueError("send either `ids` or `filter`")
        if self.ids is not None and self.exclude_ids:
            raise ValueError("`exclude_ids` goes with `filter`")
        return self


class BulkAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["add_to_list", "remove_from_list", "delete", "suppress"]
    selection: LeadSelection
    list_id: str | None = None
    reason: str | None = Field(default=None, max_length=500)


class BulkResult(BaseModel):
    matched: int
    affected: int
