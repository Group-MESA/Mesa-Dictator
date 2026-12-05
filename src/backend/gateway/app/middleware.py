"""HTTP middleware for request context, security headers, CORS, and auth rate limiting."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from .log_buffer import AuditLogBuffer
from .service import (
    SlidingWindowRateLimiter,
    build_error_payload,
    resolve_request_id,
)

HSTS_HEADER_VALUE = "max-age=63072000; includeSubDomains"


def _apply_security_headers(response: Response, *, request_id: str, path: str) -> None:
    response.headers["Strict-Transport-Security"] = HSTS_HEADER_VALUE
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Request-ID"] = request_id
    if path.startswith("/api/v1/auth/") or path.startswith("/internal/"):
        response.headers["Cache-Control"] = "no-store"


def _resolve_rate_limit_bucket(method: str, path: str) -> str | None:
    normalized_path = path.rstrip("/")
    match (method.upper(), normalized_path):
        case ("POST", "/api/v1/auth/register"):
            return "auth_register"
        case ("POST", "/api/v1/auth/token"):
            return "auth_token"
        case _:
            return None


class RequestContextAndSecurityMiddleware(BaseHTTPMiddleware):
    """Attach X-Request-ID, enforce auth rate limits, and set security headers."""

    async def dispatch(
        self,
        request: Request,
        call_next: RequestResponseEndpoint,
    ) -> Response:
        request_id = resolve_request_id(request.headers.get("X-Request-ID"))
        request.state.request_id = request_id
        path = request.url.path

        rate_bucket = _resolve_rate_limit_bucket(request.method, path)
        if rate_bucket is not None:
            client_ip = (
                request.client.host
                if request.client is not None and request.client.host
                else "unknown"
            )
            rate_limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter
            allowed, retry_after = rate_limiter.check(client_ip, route_bucket=rate_bucket)
            if not allowed:
                log_buffer: AuditLogBuffer = request.app.state.log_buffer
                await log_buffer.record(
                    "GATEWAY_RATE_LIMITED",
                    level="WARNING",
                    request_id=request_id,
                    message=f"Rate limit exceeded for {rate_bucket}",
                    metadata={
                        "client_ip": client_ip,
                        "bucket": rate_bucket,
                        "path": path,
                        "retry_after": retry_after,
                    },
                )
                response = JSONResponse(
                    status_code=429,
                    content=build_error_payload(
                        "RATE_LIMIT_EXCEEDED",
                        "Too many authentication requests. Please retry later.",
                        request_id=request_id,
                        details={"retry_after_seconds": retry_after},
                    ),
                    headers={"Retry-After": str(retry_after)},
                )
                _apply_security_headers(response, request_id=request_id, path=path)
                return response

        response = await call_next(request)
        _apply_security_headers(response, request_id=request_id, path=path)
        return response


def configure_cors(app: FastAPI, allowed_origins: Sequence[str]) -> None:
    """Restrict CORS strictly to the standalone SvelteKit frontend origins."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Accept"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
