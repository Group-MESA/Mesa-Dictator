"""FastAPI application setup and lifespan management for the Application Programming Interface (API) Gateway."""

from __future__ import annotations

import os
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .config import GatewaySettings, load_settings
from .log_buffer import AuditLogBuffer
from .middleware import (
    RequestContextAndSecurityMiddleware,
    _apply_security_headers,
    configure_cors,
)
from .routes import router
from .service import (
    ActiveSessionCache,
    GatewayError,
    SlidingWindowRateLimiter,
    build_error_payload,
    normalize_upstream_error,
    resolve_request_id,
)


def _initial_cors_origins(settings: GatewaySettings | None) -> tuple[str, ...]:
    """Read Cross-Origin Resource Sharing (CORS) origins from environment variables or defaults without loading secret files at import time."""
    if settings is not None:
        return settings.allowed_origins
    raw = os.environ.get("ALLOWED_ORIGINS") or os.environ.get("ALLOWED_ORIGIN")
    if raw:
        parsed = tuple(
            item.strip().rstrip("/")
            for item in raw.split(",")
            if item.strip() and item.strip() != "*"
        )
        if parsed:
            return parsed
    return GatewaySettings().allowed_origins


def _extract_request_id(request: Request) -> str:
    """Return the request identifier from request state or resolve it from headers."""
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    return resolve_request_id(request.headers.get("X-Request-ID"))


def _sanitize_validation_errors(raw_errors: Any) -> list[dict[str, Any]]:
    """Remove raw user input values from Pydantic validation errors."""
    cleaned: list[dict[str, Any]] = []
    if not isinstance(raw_errors, (list, tuple)):
        return cleaned
    for err in raw_errors:
        match err:
            case {"loc": loc, "msg": str(msg), "type": str(err_type)}:
                cleaned.append({"loc": list(loc), "msg": msg, "type": err_type})
            case _:
                cleaned.append({"msg": "Invalid input."})
    return cleaned


def create_app(
    settings: GatewaySettings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    """Create and configure the Gateway FastAPI application, loading secrets on startup."""

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        """Initialize runtime configuration, caches, and the shared upstream Hypertext Transfer Protocol (HTTP) client."""
        active_settings = settings if settings is not None else load_settings()
        app_instance.state.settings = active_settings

        if settings is None:
            app_instance.state.log_buffer = AuditLogBuffer(
                maxlen=active_settings.log_buffer_maxlen,
                service_name=active_settings.service_name,
            )
            app_instance.state.rate_limiter = SlidingWindowRateLimiter(
                max_requests=active_settings.auth_rate_limit_requests,
                window_seconds=active_settings.auth_rate_limit_window_seconds,
            )
            app_instance.state.session_cache = ActiveSessionCache(
                ttl_seconds=active_settings.session_cache_ttl_seconds,
            )

        managed_client: httpx.AsyncClient | None = None
        if http_client is not None:
            app_instance.state.http_client = http_client
        else:
            # Verify upstream Transport Layer Security (TLS) using the project Certificate Authority (CA) bundle when present.
            verify_target: ssl.SSLContext | bool = (
                ssl.create_default_context(cafile=str(active_settings.ca_cert_path))
                if active_settings.ca_cert_path.is_file()
                else True
            )
            managed_client = httpx.AsyncClient(
                verify=verify_target,
                timeout=httpx.Timeout(active_settings.upstream_timeout_seconds),
                limits=httpx.Limits(
                    max_connections=1000, max_keepalive_connections=200
                ),
                follow_redirects=False,
            )
            app_instance.state.http_client = managed_client

        try:
            yield
        finally:
            if managed_client is not None:
                await managed_client.aclose()

    gateway_app = FastAPI(
        title="Monster Tamers - API Gateway",
        version=__version__,
        description=(
            "Single public HTTPS entry point (:8443) enforcing RS256 JWT + live "
            "revocation checks, rate limiting, security headers, and acyclic routing."
        ),
        lifespan=lifespan,
        # Disable built-in telemetry to avoid a FastAPI 0.165 / opentelemetry-api incompatibility.
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    initial_settings = settings if settings is not None else GatewaySettings()
    gateway_app.state.settings = settings
    gateway_app.state.http_client = http_client
    gateway_app.state.log_buffer = AuditLogBuffer(
        maxlen=initial_settings.log_buffer_maxlen,
        service_name=initial_settings.service_name,
    )
    gateway_app.state.rate_limiter = SlidingWindowRateLimiter(
        max_requests=initial_settings.auth_rate_limit_requests,
        window_seconds=initial_settings.auth_rate_limit_window_seconds,
    )
    gateway_app.state.session_cache = ActiveSessionCache(
        ttl_seconds=initial_settings.session_cache_ttl_seconds,
    )

    # Add Cross-Origin Resource Sharing (CORS) middleware last so it wraps all responses, including 429 and error responses.
    gateway_app.add_middleware(RequestContextAndSecurityMiddleware)
    configure_cors(gateway_app, _initial_cors_origins(settings))

    @gateway_app.exception_handler(GatewayError)
    async def handle_gateway_error(
        request: Request,
        exc: GatewayError,
    ) -> JSONResponse:
        """Format GatewayError exceptions into the standard error envelope."""
        request_id = _extract_request_id(request)
        return JSONResponse(
            status_code=exc.status_code,
            content=build_error_payload(
                exc.code,
                exc.message,
                request_id=request_id,
                details=exc.details,
            ),
            headers=exc.headers or None,
        )

    @gateway_app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        """Return sanitized 422 validation errors without echoing raw user input."""
        request_id = _extract_request_id(request)
        return JSONResponse(
            status_code=422,
            content=build_error_payload(
                "VALIDATION_ERROR",
                "Request validation failed.",
                request_id=request_id,
                details={"errors": _sanitize_validation_errors(exc.errors())},
            ),
        )

    @gateway_app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        """Normalize Starlette and FastAPI Hypertext Transfer Protocol (HTTP) exceptions into the standard error envelope."""
        request_id = _extract_request_id(request)
        payload = normalize_upstream_error(
            exc.status_code,
            {"detail": exc.detail},
            request_id=request_id,
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=payload,
            headers=exc.headers or None,
        )

    @gateway_app.exception_handler(Exception)
    async def handle_unhandled_exception(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        """Return a generic 500 JavaScript Object Notation (JSON) error response for unexpected unhandled exceptions."""
        request_id = _extract_request_id(request)
        response = JSONResponse(
            status_code=500,
            content=build_error_payload(
                "INTERNAL_SERVER_ERROR",
                "An unexpected internal server error occurred.",
                request_id=request_id,
            ),
        )
        _apply_security_headers(response, request_id=request_id, path=request.url.path)
        return response

    gateway_app.include_router(router)
    return gateway_app


app = create_app()
