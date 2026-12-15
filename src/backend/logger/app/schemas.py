"""Data models for logger Application Programming Interface (API) responses and stored MongoDB log events."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# Allowed microservice names used by the poller and query filters.
ServiceName = Literal["gateway", "registration", "login", "cards_team", "duels"]

# Safe character set for the event_type query parameter on GET /logs.
EVENT_TYPE_PATTERN = r"^[A-Za-z0-9_.:-]{1,128}$"


class ErrorDetail(BaseModel):
    """Details of a single error returned to the client."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str
    message: str
    details: dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    """Standard JavaScript Object Notation (JSON) wrapper for all error responses."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    error: ErrorDetail


class LogEvent(BaseModel):
    """Cleaned log event stored in the MongoDB events collection."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    service: ServiceName
    event_id: int = Field(ge=0)
    timestamp: datetime
    event_type: str = Field(min_length=1)
    level: str = Field(default="INFO", min_length=1)
    user_id: str | None = None
    request_id: str | None = None
    message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    ingested_at: datetime


class LogsResponse(BaseModel):
    """Response body for GET /logs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    count: int = Field(ge=0)
    logs: list[LogEvent]


class PollNowResponse(BaseModel):
    """Response body for POST /logs/poll-now."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    polled_services: int = Field(ge=0)
    ingested: int = Field(ge=0)


class ServicePollStatus(BaseModel):
    """Last poll timestamp, cursor, and error state for one target service."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    last_cursor: int = Field(default=0, ge=0)
    last_success_at: datetime | None = None
    last_attempt_at: datetime | None = None
    last_error: str | None = None


class HealthResponse(BaseModel):
    """Response body for GET /health."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: Literal["ok", "degraded"]
    service: Literal["logger"] = "logger"
    mongodb_connected: bool
    poll_interval_seconds: float
    services: dict[str, ServicePollStatus]
