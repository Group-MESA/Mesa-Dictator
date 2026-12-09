"""Pydantic v2 request and response schemas for the Registration service."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class ErrorDetail(BaseModel):
    """Structured error payload adhering to GUIDELINE.md."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str
    message: str
    details: dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    """Uniform error wrapper returned across all endpoints."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    error: ErrorDetail


class HealthResponse(BaseModel):
    """Response body for GET /health."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: Literal["ok"] = "ok"
    service: Literal["registration"] = "registration"


class RegisterRequest(BaseModel):
    """Request payload for POST /register (US-01)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    username: str = Field(min_length=3, max_length=24, pattern=r"^[a-zA-Z0-9_]+$")
    password: str = Field(min_length=8, max_length=128)
    email: EmailStr | None = None


class RegisterResponse(BaseModel):
    """Response body for POST /register."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str
    username: str
    created_at: str


class BloomFilterResponse(BaseModel):
    """Response body for GET /internal/bloom-filter."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: int = Field(ge=0)
    bit_size: int = Field(gt=0)
    hash_count: int = Field(gt=0)
    salt: str = Field(min_length=1)
    bitset_b64: str = Field(min_length=1)


class VerifyCredentialsRequest(BaseModel):
    """Request payload for POST /internal/verify-credentials."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    username: str = Field(min_length=3, max_length=24)
    password: str = Field(min_length=8, max_length=128)


class VerifyCredentialsResponse(BaseModel):
    """Response body for POST /internal/verify-credentials."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    valid: Literal[True] = True
    user_id: str
    username: str


class AuditLogEvent(BaseModel):
    """Single sanitized audit event exposed by GET /internal/logs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    event_id: int = Field(ge=1)
    service: str
    event_type: str
    timestamp: str
    level: str
    user_id: str | None = None
    request_id: str | None = None
    message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class InternalLogsResponse(BaseModel):
    """Response body for GET /internal/logs polled by logger."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    next_cursor: int = Field(ge=0)
    events: list[AuditLogEvent]
