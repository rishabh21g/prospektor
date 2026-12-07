"""Shapes of the system endpoints."""

from typing import Literal

from pydantic import BaseModel


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class Readiness(BaseModel):
    status: Literal["ok", "degraded"]
    # Present when degraded: `postgres`, `redis`, `queue`.
    checks: dict[str, bool] | None = None


class Features(BaseModel):
    scoring: bool
    verification: bool
    email_finding: bool
    browser_crawl: bool


class MetaLimits(BaseModel):
    export_sync_rows: int
    bulk_selection: int


class Meta(BaseModel):
    version: str
    env: str
    signup_mode: str
    signup_credits: int
    email_mode: str
    email_verification_required: bool
    features: Features
    limits: MetaLimits
