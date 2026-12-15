"""FastAPI dependencies for internal service authentication and user JSON Web Token (JWT) verification."""

from __future__ import annotations

from urllib.parse import quote

import httpx
from fastapi import Header, Request

from .config import GatewaySettings
from .log_buffer import AuditLogBuffer
from .service import (
    GatewayError,
    VerifiedTokenClaims,
    decode_and_verify_jwt,
    evaluate_session_status,
    extract_bearer_token,
    resolve_request_id,
    verify_internal_token,
)


def _get_request_id(request: Request) -> str:
    """Return the request identifier stored in request state or resolve it from headers."""
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    return resolve_request_id(request.headers.get("X-Request-ID"))


async def require_internal_service_token(
    request: Request,
    x_internal_service_token: str | None = Header(
        default=None,
        alias="X-Internal-Service-Token",
    ),
) -> None:
    """Check X-Internal-Service-Token on internal endpoints."""
    settings: GatewaySettings = request.app.state.settings
    log_buffer: AuditLogBuffer = request.app.state.log_buffer
    request_id = _get_request_id(request)

    if not verify_internal_token(
        x_internal_service_token, settings.internal_service_token
    ):
        await log_buffer.record(
            "GATEWAY_INTERNAL_AUTH_REJECTED",
            level="WARNING",
            request_id=request_id,
            message="Rejected /internal request with invalid or missing service token",
            metadata={
                "method": request.method,
                "path": request.url.path,
            },
        )
        raise GatewayError(
            403,
            "FORBIDDEN_INTERNAL",
            "Invalid or missing internal service token.",
        )


async def require_authenticated_user(
    request: Request,
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> VerifiedTokenClaims:
    """Verify the RSA Signature with SHA-256 (RS256) Bearer JSON Web Token (JWT) and confirm the session is still active on login."""
    settings: GatewaySettings = request.app.state.settings
    log_buffer: AuditLogBuffer = request.app.state.log_buffer
    http_client: httpx.AsyncClient = request.app.state.http_client
    request_id = _get_request_id(request)

    try:
        raw_token = extract_bearer_token(authorization)
        claims = decode_and_verify_jwt(raw_token, settings.jwt_public_key_pem)
    except GatewayError as exc:
        await log_buffer.record(
            "GATEWAY_AUTH_REJECTED",
            level="WARNING",
            request_id=request_id,
            message="Bearer JWT verification failed",
            metadata={
                "code": exc.code,
                "method": request.method,
                "path": request.url.path,
            },
        )
        raise

    if (
        len(claims.jti) > 128
        or "/" in claims.jti
        or "\\" in claims.jti
        or ".." in claims.jti
    ):
        await log_buffer.record(
            "GATEWAY_AUTH_REJECTED",
            level="WARNING",
            user_id=claims.user_id,
            request_id=request_id,
            message="Malformed jti claim in Bearer JWT",
            metadata={
                "code": "INVALID_TOKEN",
                "reason": "malformed_jti",
                "path": request.url.path,
            },
        )
        raise GatewayError(
            401, "INVALID_TOKEN", "Malformed session identifier in token."
        )

    session_cache = getattr(request.app.state, "session_cache", None)
    if session_cache is not None and session_cache.is_active(claims.jti):
        request.state.user_claims = claims
        return claims

    safe_jti = quote(claims.jti, safe="")
    session_url = f"{settings.login_url}/internal/sessions/{safe_jti}"
    internal_headers = {
        "X-Internal-Service-Token": settings.internal_service_token,
        "X-Request-ID": request_id,
    }

    try:
        response = await http_client.get(session_url, headers=internal_headers)
    except httpx.TimeoutException as exc:
        await log_buffer.record(
            "GATEWAY_UPSTREAM_ERROR",
            level="ERROR",
            user_id=claims.user_id,
            request_id=request_id,
            message="Login service timed out during session verification",
            metadata={
                "upstream_service": "login",
                "upstream_path": "/internal/sessions/{jti}",
                "reason": "timeout",
            },
        )
        raise GatewayError(
            504,
            "UPSTREAM_TIMEOUT",
            "Login service timed out while verifying session status.",
            details={"service": "login"},
        ) from exc
    except httpx.RequestError as exc:
        await log_buffer.record(
            "GATEWAY_UPSTREAM_ERROR",
            level="ERROR",
            user_id=claims.user_id,
            request_id=request_id,
            message="Login service unreachable during session verification",
            metadata={
                "upstream_service": "login",
                "upstream_path": "/internal/sessions/{jti}",
                "reason": "request_error",
            },
        )
        raise GatewayError(
            502,
            "AUTH_UPSTREAM_ERROR",
            "Login service is unreachable while verifying session status.",
            details={"service": "login"},
        ) from exc

    try:
        session_payload = response.json()
    except ValueError:
        session_payload = None

    try:
        evaluate_session_status(
            response.status_code,
            session_payload,
            expected_jti=claims.jti,
        )
    except GatewayError as exc:
        match exc.code:
            case "SESSION_REVOKED":
                if session_cache is not None:
                    session_cache.evict(claims.jti)
                await log_buffer.record(
                    "GATEWAY_SESSION_REVOKED",
                    level="WARNING",
                    user_id=claims.user_id,
                    request_id=request_id,
                    message="Rejected revoked or inactive session token",
                    metadata={
                        "method": request.method,
                        "path": request.url.path,
                    },
                )
            case _:
                await log_buffer.record(
                    "GATEWAY_UPSTREAM_ERROR",
                    level="ERROR",
                    user_id=claims.user_id,
                    request_id=request_id,
                    message="Invalid session verification response from login service",
                    metadata={
                        "upstream_service": "login",
                        "upstream_status": response.status_code,
                        "reason": exc.code,
                    },
                )
        raise

    if session_cache is not None:
        session_cache.mark_active(claims.jti, token_exp=claims.exp)
    request.state.user_claims = claims
    return claims
