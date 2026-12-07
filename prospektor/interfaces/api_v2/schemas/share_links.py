"""Shapes of the share-link endpoints."""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from prospektor.storage.share_links import DEFAULT_DAYS, MAX_DAYS

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Kind = Literal["search", "list"]


class ShareTarget(BaseModel):
    kind: Kind
    id: str


class ShareLink(BaseModel):
    id: str
    target: ShareTarget
    title: str
    created_by: str | None
    created_at: datetime
    expires_at: datetime


class ShareLinkCreated(ShareLink):
    # The address with the secret in it: in this answer and nowhere afterwards.
    url: str


class ShareLinkList(BaseModel):
    data: list[ShareLink]


class ShareLinkCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    search_id: str | None = None
    list_id: str | None = None
    title: Title | None = None
    expires_in_days: int = Field(default=DEFAULT_DAYS, ge=1, le=MAX_DAYS)

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        if (self.search_id is None) == (self.list_id is None):
            raise ValueError("send exactly one of `search_id` and `list_id`")
        return self


class SharedRead(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Any text: one that opens nothing is answered `404`, whatever its shape.
    token: str = Field(min_length=1, max_length=200)
    cursor: str | None = Field(default=None, max_length=1024)
    limit: int = Field(default=50, ge=1, le=100)


class SharedBusiness(BaseModel):
    """All a stranger is shown of a lead. A field is public only by being added here."""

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
    phones: list[str] = []
    emails: list[str] = []


class SharedResults(BaseModel):
    title: str
    kind: Kind
    expires_at: datetime
    data: list[SharedBusiness]
    next_cursor: str | None = None
