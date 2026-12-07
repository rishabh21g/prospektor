"""Shapes of the AI endpoints: the ideal customer read off a website, and a drafted first email."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from prospektor.ai.jobs import JobError, JobStatus
from prospektor.ai.site_profile import IcpProfile


class IcpFromSiteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=4, max_length=2048)


class IcpJob(BaseModel):
    id: str
    status: JobStatus
    url: str
    created_at: datetime
    finished_at: datetime | None = None
    profile: IcpProfile | None = None
    icp: str | None = None
    pages_read: int = 0
    generated_by: Literal["model", "heuristic"] | None = None
    error: JobError | None = None


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    offer: str | None = Field(default=None, max_length=1000)
    tone: str | None = Field(default=None, max_length=100)
    sender_name: str | None = Field(default=None, max_length=120)
    sender_company: str | None = Field(default=None, max_length=200)
    sequence: bool = False


class GateResult(BaseModel):
    passed: bool
    issues: list[str]


class SequenceEmail(BaseModel):
    step: int
    subject: str
    body: str
    delay_days: int
    gate: GateResult


class EmailDraft(BaseModel):
    lead_id: str
    subject: str
    body: str
    facts_used: list[str]
    gate: GateResult
    generated_by: Literal["model", "template"]
    model: str | None = None
    sequence: list[SequenceEmail] = []
    credits_charged: int = 0
