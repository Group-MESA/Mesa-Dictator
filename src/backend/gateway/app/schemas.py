"""Pydantic v2 response schemas for the API Gateway."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class GatewayBaseSchema(BaseModel):
    """Strict Pydantic v2 base model forbidding extra fields and stripping strings."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ErrorDetailSchema(GatewayBaseSchema):
    """Inner error structure of the uniform MESA error response."""

    code: str
    message: str
    details: dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponseSchema(GatewayBaseSchema):
    """Canonical uniform error envelope returned by the API Gateway."""

    error: ErrorDetailSchema


class HealthResponseSchema(GatewayBaseSchema):
    """Healthcheck response returned by GET /health."""

    status: str = "ok"
    service: str = "gateway"


class AuditLogEventSchema(GatewayBaseSchema):
    """Structured sanitized audit event exposed for logger pull (`src/backend/logger`)."""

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
    """Cursor-paginated response returned by GET /internal/logs."""

    service: str
    next_cursor: int = Field(ge=0)
    events: list[AuditLogEventSchema]
