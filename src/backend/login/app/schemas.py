"""Pydantic v2 request and response schemas for the Login service."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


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
    service: Literal["login"] = "login"


class TokenResponse(BaseModel):
    """Response body for POST /token (US-02)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(gt=0)


class LogoutResponse(BaseModel):
    """Response body for POST /logout (US-05)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    message: str = "Session revoked successfully."


class SessionInfoResponse(BaseModel):
    """Response body for GET /session."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str
    username: str
    jti: str
    expires_at: str


class JWKItem(BaseModel):
    """Single RSA public JWK entry in JWKS."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    kty: Literal["RSA"]
    use: Literal["sig"]
    alg: Literal["RS256"]
    kid: str
    n: str
    e: str


class JWKSResponse(BaseModel):
    """Response body for GET /.well-known/jwks.json."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    keys: list[JWKItem]


class InternalSessionStatusResponse(BaseModel):
    """Response body for GET /internal/sessions/{jti}."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    jti: str
    active: bool
    revoked: bool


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
