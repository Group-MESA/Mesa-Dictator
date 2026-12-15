"""FastAPI application factory, lifespan wiring, security headers, and exception handlers."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from starlette.exceptions import HTTPException as StarletteHTTPException

from .bloom_client import (
    InvalidCredentialsError,
    RegistrationBloomClient,
    UpstreamServiceError,
)
from .config import Settings, load_settings
from .log_buffer import AuditLogBuffer
from .repository import SessionRepository
from .routes import router
from .schemas import ErrorDetail, ErrorResponse
from .security import InvalidInternalTokenError, InvalidTokenError, JWTManager
from .service import LoginService, UnsupportedGrantTypeError

logger = logging.getLogger(__name__)

_SECURITY_HEADERS: dict[str, str] = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


def _resolve_request_id(request: Request) -> str:
    """Reuse a valid X-Request-ID header or generate a new Universally Unique Identifier (UUID)."""
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    raw_header = request.headers.get("X-Request-ID")
    if raw_header:
        cleaned = raw_header.strip()
        if 1 <= len(cleaned) <= 128 and "\n" not in cleaned and "\r" not in cleaned:
            return cleaned
    return str(uuid.uuid4())


def _sanitize_validation_errors(raw_errors: Any) -> list[dict[str, Any]]:
    """Remove raw input values from validation errors so secrets are not echoed."""
    cleaned: list[dict[str, Any]] = []
    if not isinstance(raw_errors, list):
        return cleaned
    for err in raw_errors:
        match err:
            case {"loc": loc, "msg": str(msg), "type": str(err_type)}:
                cleaned.append({"loc": list(loc), "msg": msg, "type": err_type})
            case _:
                cleaned.append({"msg": "Invalid input."})
    return cleaned


def _error_json_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    """Build a standard JavaScript Object Notation (JSON) error response with security headers including HTTP Strict Transport Security (HSTS)."""
    request_id = _resolve_request_id(request)
    body = ErrorResponse(
        error=ErrorDetail(
            code=code,
            message=message,
            details=details,
            request_id=request_id,
        )
    )
    response = JSONResponse(
        status_code=status_code,
        content=body.model_dump(mode="json"),
    )
    response.headers["X-Request-ID"] = request_id
    for header_name, header_val in _SECURITY_HEADERS.items():
        response.headers[header_name] = header_val
    return response


def create_app(
    *,
    settings: Settings | None = None,
    redis_client: Redis | None = None,
    http_client: httpx.AsyncClient | None = None,
    bloom_client: RegistrationBloomClient | None = None,
    jwt_manager: JWTManager | None = None,
    session_repo: SessionRepository | None = None,
    log_buffer: AuditLogBuffer | None = None,
) -> FastAPI:
    """Create and configure the Login FastAPI application with optional dependency overrides for testing."""

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        """Initialize service dependencies on startup and close owned clients on shutdown."""
        active_settings: Settings | None = getattr(fastapi_app.state, "settings", None)
        if active_settings is None:
            active_settings = load_settings()
            fastapi_app.state.settings = active_settings

        active_log_buffer: AuditLogBuffer | None = getattr(
            fastapi_app.state, "log_buffer", None
        )
        if active_log_buffer is None:
            active_log_buffer = AuditLogBuffer(
                max_events=active_settings.log_buffer_maxlen
            )
            fastapi_app.state.log_buffer = active_log_buffer

        owns_redis = False
        active_redis: Redis | None = getattr(fastapi_app.state, "redis", None)
        if active_redis is None and (
            getattr(fastapi_app.state, "bloom_client", None) is None
            or getattr(fastapi_app.state, "session_repo", None) is None
        ):
            active_redis = Redis.from_url(
                active_settings.redis_url, decode_responses=False
            )
            fastapi_app.state.redis = active_redis
            owns_redis = True

        owns_bloom_client = False
        active_bloom: RegistrationBloomClient | None = getattr(
            fastapi_app.state, "bloom_client", None
        )
        if active_bloom is None:
            if active_redis is None:
                raise RuntimeError("Redis client is required for Bloom client.")
            injected_http: httpx.AsyncClient | None = getattr(
                fastapi_app.state, "http_client", None
            )
            active_bloom = RegistrationBloomClient(
                active_settings,
                active_redis,
                http_client=injected_http,
            )
            fastapi_app.state.bloom_client = active_bloom
            owns_bloom_client = True

        active_jwt: JWTManager | None = getattr(fastapi_app.state, "jwt_manager", None)
        if active_jwt is None:
            active_jwt = JWTManager.from_settings(active_settings)
            fastapi_app.state.jwt_manager = active_jwt

        active_repo: SessionRepository | None = getattr(
            fastapi_app.state, "session_repo", None
        )
        if active_repo is None:
            if active_redis is None:
                raise RuntimeError("Redis client is required for SessionRepository.")
            active_repo = SessionRepository(active_redis)
            fastapi_app.state.session_repo = active_repo

        await active_bloom.warmup()

        fastapi_app.state.service = LoginService(
            bloom_client=active_bloom,
            jwt_manager=active_jwt,
            session_repo=active_repo,
            log_buffer=active_log_buffer,
        )

        try:
            yield
        finally:
            if owns_bloom_client:
                await active_bloom.aclose()
            if owns_redis and active_redis is not None:
                await active_redis.aclose()

    fastapi_app = FastAPI(
        title="Monster Tamers - Login Service",
        version="1.0.0",
        description=(
            "OAuth2 Password Grant, Bloom Filter pre-check, "
            "RS256 JWT issuance, and session/revocation on Redis."
        ),
        servers=[
            {
                "url": "https://login:8002",
                "description": "Internal Docker Compose HTTPS",
            },
            {
                "url": "https://localhost:8002",
                "description": "Local isolated Bruno testing",
            },
        ],
        lifespan=lifespan,
        # Disable FastAPI's built-in OpenTelemetry (OTel) middleware (incompatible with opentelemetry-api 1.46.0).
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    if settings is not None:
        fastapi_app.state.settings = settings
    if redis_client is not None:
        fastapi_app.state.redis = redis_client
    if http_client is not None:
        fastapi_app.state.http_client = http_client
    if bloom_client is not None:
        fastapi_app.state.bloom_client = bloom_client
    if jwt_manager is not None:
        fastapi_app.state.jwt_manager = jwt_manager
    if session_repo is not None:
        fastapi_app.state.session_repo = session_repo
    if log_buffer is not None:
        fastapi_app.state.log_buffer = log_buffer

    @fastapi_app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next):
        """Attach X-Request-ID, HTTP Strict Transport Security (HSTS), and other security headers to every response."""
        request_id = _resolve_request_id(request)
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error(
                "Unhandled error (%s) for request_id=%s",
                type(exc).__name__,
                request_id,
            )
            return _error_json_response(
                status_code=500,
                code="INTERNAL_SERVER_ERROR",
                message="An internal server error occurred.",
                request=request,
            )
        response.headers["X-Request-ID"] = request_id
        for header_name, header_val in _SECURITY_HEADERS.items():
            response.headers[header_name] = header_val
        return response

    @fastapi_app.exception_handler(InvalidCredentialsError)
    async def handle_invalid_credentials(
        request: Request, exc: InvalidCredentialsError
    ) -> JSONResponse:
        """Handle failed authentication or Bloom Filter rejection (Hypertext Transfer Protocol (HTTP) 401)."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
        )

    @fastapi_app.exception_handler(InvalidTokenError)
    async def handle_invalid_token(
        request: Request, exc: InvalidTokenError
    ) -> JSONResponse:
        """Handle missing, invalid, expired, or revoked bearer JSON Web Tokens (JWTs) (Hypertext Transfer Protocol (HTTP) 401)."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
        )

    @fastapi_app.exception_handler(InvalidInternalTokenError)
    async def handle_invalid_internal_token(
        request: Request, exc: InvalidInternalTokenError
    ) -> JSONResponse:
        """Handle invalid or missing X-Internal-Service-Token headers (Hypertext Transfer Protocol (HTTP) 403)."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
        )

    @fastapi_app.exception_handler(UpstreamServiceError)
    async def handle_upstream_error(
        request: Request, exc: UpstreamServiceError
    ) -> JSONResponse:
        """Handle Registration service unavailability or malformed replies (Hypertext Transfer Protocol (HTTP) 503)."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
        )

    @fastapi_app.exception_handler(UnsupportedGrantTypeError)
    async def handle_unsupported_grant_type(
        request: Request, exc: UnsupportedGrantTypeError
    ) -> JSONResponse:
        """Handle unsupported Open Authorization 2.0 (OAuth2) grant_type values on POST /token (Hypertext Transfer Protocol (HTTP) 422)."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
        )

    @fastapi_app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Handle FastAPI request validation errors with sanitized details (Hypertext Transfer Protocol (HTTP) 422)."""
        return _error_json_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details={"errors": _sanitize_validation_errors(exc.errors())},
            request=request,
        )

    @fastapi_app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        """Map Starlette Hypertext Transfer Protocol (HTTP) exceptions to the standard error envelope."""
        match exc.status_code:
            case 400:
                code = "BAD_REQUEST"
            case 401:
                code = "UNAUTHORIZED"
            case 403:
                code = "FORBIDDEN"
            case 404:
                code = "NOT_FOUND"
            case 405:
                code = "METHOD_NOT_ALLOWED"
            case 409:
                code = "CONFLICT"
            case 422:
                code = "VALIDATION_ERROR"
            case status_code:
                code = f"HTTP_{status_code}"

        message = str(exc.detail) if exc.detail else "HTTP error."
        return _error_json_response(
            status_code=exc.status_code,
            code=code,
            message=message,
            request=request,
        )

    @fastapi_app.exception_handler(Exception)
    async def handle_unhandled_exception(
        request: Request, exc: Exception
    ) -> JSONResponse:
        """Catch-all handler returning a generic Hypertext Transfer Protocol (HTTP) 500 JavaScript Object Notation (JSON) error without leaking internals."""
        request_id = _resolve_request_id(request)
        logger.error(
            "Unhandled error (%s) for request_id=%s",
            type(exc).__name__,
            request_id,
        )
        return _error_json_response(
            status_code=500,
            code="INTERNAL_SERVER_ERROR",
            message="An internal server error occurred.",
            request=request,
        )

    fastapi_app.include_router(router)
    return fastapi_app


# Default Asynchronous Server Gateway Interface (ASGI) application for Uvicorn.
app = create_app()
