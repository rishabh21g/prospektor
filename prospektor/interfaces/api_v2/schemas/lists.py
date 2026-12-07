"""Shapes of the list endpoints."""

from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from prospektor.storage.lead_selection import Selection

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Description = Annotated[str, StringConstraints(max_length=2000)]


class LeadList(BaseModel):
    id: str
    name: str
    description: str
    lead_count: int
    created_by: str | None
    created_at: datetime
    updated_at: datetime


class ListCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    description: Description = ""


class ListUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | None = None
    description: Description | None = None


class Members(BaseModel):
    """`{selection: {ids} or {filter, exclude_ids?}}`: leads are named by id or by a filter."""

    model_config = ConfigDict(extra="forbid")

    selection: Selection

    @model_validator(mode="after")
    def _ids_or_filter(self) -> Self:
        if self.selection.ids is None and self.selection.filter is None:
            raise ValueError("selection takes ids or filter")
        return self


class Changed(BaseModel):
    matched: int
    affected: int
