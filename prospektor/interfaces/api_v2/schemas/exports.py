"""Shapes of the export endpoints."""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from prospektor.storage.lead_selection import Selection

Format = Literal["csv", "jsonl"]
SourceName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,40}$")]


class ExportActor(BaseModel):
    type: str
    id: str | None


class Export(BaseModel):
    id: str
    status: Literal["queued", "running", "done", "failed", "expired"]
    format: Format
    selection: dict[str, Any]
    columns: list[str] | None
    row_count: int | None
    size_bytes: int | None
    created_by: ExportActor
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None
    error: str | None


class ExportCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selection: Selection
    format: Format = "csv"
    columns: list[str] | None = Field(default=None, min_length=1, max_length=64)
    exclude_sources: list[SourceName] = Field(default_factory=list, max_length=32)
