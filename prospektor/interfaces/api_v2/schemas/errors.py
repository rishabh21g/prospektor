"""The error envelope as a schema, so the OpenAPI document carries it."""

from typing import Any

from pydantic import BaseModel


class ErrorBody(BaseModel):
    code: str
    message: str
    # Field path to message, on validation errors.
    fields: dict[str, str] | None = None
    details: dict[str, Any] | None = None
    request_id: str


class ErrorEnvelope(BaseModel):
    error: ErrorBody
