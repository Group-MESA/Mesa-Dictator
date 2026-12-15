"""Pydantic response schemas for the Application Programming Interface (API) Gateway."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GatewayBaseSchema(BaseModel):
    """Base schema that forbids extra fields and strips whitespace."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ErrorDetailSchema(GatewayBaseSchema):
    """Error details payload."""

    code: str
    message: str
    details: dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponseSchema(GatewayBaseSchema):
    """Standard error response wrapper."""

    error: ErrorDetailSchema


class HealthResponseSchema(GatewayBaseSchema):
    """Response model for GET /health."""

    status: str = "ok"
    service: str = "gateway"


class AuditLogEventSchema(GatewayBaseSchema):
    """Single audit log event returned to the logger service."""

    event_id: int = Field(ge=1)
    timestamp: str
    service: str
    level: str
    event_type: str
    user_id: str | None = None
    request_id: str | None = None
    message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class InternalLogsResponseSchema(GatewayBaseSchema):
    """Response model for GET /internal/logs."""

    service: str
    next_cursor: int = Field(ge=0)
    events: list[AuditLogEventSchema]
