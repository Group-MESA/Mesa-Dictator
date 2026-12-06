"""FastAPI application factory and lifespan management for the API Gateway."""

from __future__ import annotations

import os
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .config import GatewaySettings, load_settings
from .log_buffer import AuditLogBuffer
from .middleware import RequestContextAndSecurityMiddleware, configure_cors
from .routes import router
from .service import (
    GatewayError,
    SlidingWindowRateLimiter,
    build_error_payload,
    normalize_upstream_error,
    resolve_request_id,
)


def _initial_cors_origins(settings: GatewaySettings | None) -> tuple[str, ...]:
    """Determine CORS origins without reading ./secrets/ files at module import time."""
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
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    return resolve_request_id(request.headers.get("X-Request-ID"))


def create_app(
    settings: GatewaySettings | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    """Build and configure the FastAPI Gateway application.

    Avoids reading ./secrets/* at import time when `settings` is None; settings
    are loaded fail-fast inside the ASGI lifespan startup hook instead.
    """

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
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

        managed_client: httpx.AsyncClient | None = None
        if http_client is not None:
            app_instance.state.http_client = http_client
        else:
            # Always enforce TLS certificate verification:
            # build an explicit SSLContext with the project CA bundle when available
            # (avoiding httpx 0.29 DeprecationWarning on verify=<str>).
            verify_target: ssl.SSLContext | bool = (
                ssl.create_default_context(cafile=str(active_settings.ca_cert_path))
                if active_settings.ca_cert_path.is_file()
                else True
            )
            managed_client = httpx.AsyncClient(
                verify=verify_target,
                timeout=httpx.Timeout(active_settings.upstream_timeout_seconds),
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
        # Disable FastAPI 0.165 native OpenTelemetry middleware:
        # 1) MESA uses its own pull-based `logger` service (GET /internal/logs);
        # 2) Avoids TypeError in fastapi==0.165.1 telemetry._asgi with opentelemetry-api==1.46.0.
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

    # Register inner security/rate-limit middleware first, then CORS outermost
    # so even 429/error responses include CORS headers for the standalone frontend.
    gateway_app.add_middleware(RequestContextAndSecurityMiddleware)
    configure_cors(gateway_app, _initial_cors_origins(settings))

    @gateway_app.exception_handler(GatewayError)
    async def handle_gateway_error(
        request: Request,
        exc: GatewayError,
    ) -> JSONResponse:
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
        request_id = _extract_request_id(request)
        return JSONResponse(
            status_code=422,
            content=build_error_payload(
                "VALIDATION_ERROR",
                "Request validation failed.",
                request_id=request_id,
                details={"errors": jsonable_encoder(exc.errors())},
            ),
        )

    @gateway_app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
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

    gateway_app.include_router(router)
    return gateway_app


app = create_app()
