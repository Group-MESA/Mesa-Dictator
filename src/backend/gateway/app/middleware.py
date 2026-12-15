"""Pure Asynchronous Server Gateway Interface (ASGI) HTTP middleware for request context, security headers, Cross-Origin Resource Sharing (CORS), and authentication rate limiting."""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .log_buffer import AuditLogBuffer
from .service import (
    SlidingWindowRateLimiter,
    build_error_payload,
    resolve_request_id,
)

HSTS_HEADER_VALUE = "max-age=63072000; includeSubDomains"
_PRIVATE_NO_STORE_PREFIXES: tuple[str, ...] = (
    "/api/v1/player/",
    "/api/v1/collection",
    "/api/v1/team",
    "/api/v1/encounters",
    "/api/v1/duels",
)


def _apply_security_headers(
    headers: MutableHeaders, *, request_id: str, path: str
) -> None:
    """Attach HTTP Strict Transport Security (HSTS), defensive security headers, X-Request-ID, and cache policy."""
    headers["Strict-Transport-Security"] = HSTS_HEADER_VALUE
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "no-referrer"
    headers["X-Request-ID"] = request_id
    if path.startswith(("/api/v1/auth/", "/internal/")):
        headers["Cache-Control"] = "no-store"
    elif path.startswith(_PRIVATE_NO_STORE_PREFIXES):
        headers.setdefault("Cache-Control", "no-store")


def _resolve_rate_limit_bucket(method: str, path: str) -> str | None:
    """Map public authentication endpoints to their sliding-window rate limit bucket."""
    normalized_path = path.rstrip("/")
    match (method.upper(), normalized_path):
        case ("POST", "/api/v1/auth/register"):
            return "auth_register"
        case ("POST", "/api/v1/auth/token"):
            return "auth_token"
        case _:
            return None


class RequestContextAndSecurityMiddleware:
    """Pure Asynchronous Server Gateway Interface (ASGI) middleware attaching X-Request-ID, authentication rate limits, and security headers."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the downstream Asynchronous Server Gateway Interface (ASGI) application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Attach X-Request-ID, enforce authentication rate limits, and inject security headers."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        req_headers = Headers(scope=scope)
        request_id = resolve_request_id(req_headers.get("X-Request-ID"))
        state = scope.setdefault("state", {})
        state["request_id"] = request_id

        path = scope.get("path", "")
        method = scope.get("method", "GET")
        app_ref = scope.get("app")

        rate_bucket = _resolve_rate_limit_bucket(method, path)
        if rate_bucket is not None and app_ref is not None:
            client = scope.get("client")
            client_ip = client[0] if client and client[0] else "unknown"
            rate_limiter: SlidingWindowRateLimiter = app_ref.state.rate_limiter
            allowed, retry_after = rate_limiter.check(
                client_ip, route_bucket=rate_bucket
            )
            if not allowed:
                log_buffer: AuditLogBuffer = app_ref.state.log_buffer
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
                _apply_security_headers(
                    response.headers, request_id=request_id, path=path
                )
                await response(scope, receive, send)
                return

        response_started = False

        async def send_with_security_headers(message: Message) -> None:
            """Intercept HTTP response start messages to attach security headers before sending."""
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = MutableHeaders(scope=message)
                _apply_security_headers(headers, request_id=request_id, path=path)
            await send(message)

        try:
            await self.app(scope, receive, send_with_security_headers)
        except Exception as exc:
            if response_started:
                raise
            log_buffer_err: AuditLogBuffer | None = (
                getattr(app_ref.state, "log_buffer", None)
                if app_ref is not None
                else None
            )
            if log_buffer_err is not None:
                await log_buffer_err.record(
                    "GATEWAY_INTERNAL_ERROR",
                    level="ERROR",
                    request_id=request_id,
                    message="Unhandled exception inside API Gateway",
                    metadata={
                        "error_type": type(exc).__name__,
                        "method": method,
                        "path": path,
                    },
                )
            response = JSONResponse(
                status_code=500,
                content=build_error_payload(
                    "INTERNAL_SERVER_ERROR",
                    "An unexpected internal server error occurred.",
                    request_id=request_id,
                ),
            )
            _apply_security_headers(response.headers, request_id=request_id, path=path)
            await response(scope, receive, send)


def configure_cors(app: FastAPI, allowed_origins: Sequence[str]) -> None:
    """Configure Cross-Origin Resource Sharing (CORS) middleware for the allowed frontend origins."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(allowed_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID", "Accept"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )
