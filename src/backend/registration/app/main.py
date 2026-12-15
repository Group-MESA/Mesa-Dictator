"""FastAPI application factory, lifecycle management, security headers, and error handlers."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Settings, load_settings
from .log_buffer import AuditLogBuffer
from .repository import RegistrationRepository, UsernameAlreadyExistsError
from .routes import router
from .schemas import ErrorDetail, ErrorResponse
from .security import InvalidInternalTokenError, warmup_dummy_crypto
from .service import InvalidCredentialsError, RegistrationService

logger = logging.getLogger(__name__)

_SECURITY_HEADERS: dict[str, str] = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


def _resolve_request_id(request: Request) -> str:
    """Reuse a valid incoming X-Request-ID header or generate a new Universally Unique Identifier (UUID)."""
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
    """Remove input values from validation errors so secrets are not echoed back."""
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
    """Build a standardized ErrorResponse JavaScript Object Notation (JSON) payload with security headers."""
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
    repo: RegistrationRepository | None = None,
    redis_client: Redis | None = None,
    log_buffer: AuditLogBuffer | None = None,
) -> FastAPI:
    """Create and configure the registration FastAPI application, accepting dependency overrides for testing."""

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        """Initialize configuration, dummy cryptographic state, repository storage, and service dependencies on startup."""
        active_settings: Settings | None = getattr(fastapi_app.state, "settings", None)
        if active_settings is None:
            active_settings = load_settings()
            fastapi_app.state.settings = active_settings

        warmup_dummy_crypto()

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
        active_repo: RegistrationRepository | None = getattr(
            fastapi_app.state, "repo", None
        )
        if active_repo is None:
            if active_redis is None:
                active_redis = Redis.from_url(
                    active_settings.redis_url, decode_responses=False
                )
                fastapi_app.state.redis = active_redis
                owns_redis = True
            active_repo = RegistrationRepository(active_settings, active_redis)
            fastapi_app.state.repo = active_repo

        await active_repo.initialize()

        fastapi_app.state.service = RegistrationService(
            settings=active_settings,
            repo=active_repo,
            log_buffer=active_log_buffer,
        )

        try:
            yield
        finally:
            if owns_redis and active_redis is not None:
                await active_redis.aclose()

    fastapi_app = FastAPI(
        title="Monster Tamers - Registration Service",
        version="1.0.0",
        description=(
            "User registration management, Argon2id+pepper hashing, "
            "email encryption at rest, and username Bloom Filter."
        ),
        servers=[
            {
                "url": "https://registration:8001",
                "description": "Internal Docker Compose HTTPS",
            },
            {
                "url": "https://localhost:8001",
                "description": "Local isolated Bruno testing",
            },
        ],
        lifespan=lifespan,
        # Disable FastAPI telemetry (incompatible with opentelemetry-api 1.46.0).
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    if settings is not None:
        fastapi_app.state.settings = settings
    if redis_client is not None:
        fastapi_app.state.redis = redis_client
    if repo is not None:
        fastapi_app.state.repo = repo
    if log_buffer is not None:
        fastapi_app.state.log_buffer = log_buffer

    @fastapi_app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next):
        """Attach X-Request-ID and security headers, including HTTP Strict Transport Security (HSTS), while masking internal 500 errors."""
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

    @fastapi_app.exception_handler(InvalidInternalTokenError)
    async def handle_invalid_internal_token(
        request: Request, exc: InvalidInternalTokenError
    ) -> JSONResponse:
        """Return a 403 JavaScript Object Notation (JSON) error when X-Internal-Service-Token verification fails."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            request=request,
        )

    @fastapi_app.exception_handler(UsernameAlreadyExistsError)
    async def handle_duplicate_username(
        request: Request, exc: UsernameAlreadyExistsError
    ) -> JSONResponse:
        """Return a 409 error response when registering an already existing username."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details={"username": exc.username},
            request=request,
        )

    @fastapi_app.exception_handler(InvalidCredentialsError)
    async def handle_invalid_credentials(
        request: Request, exc: InvalidCredentialsError
    ) -> JSONResponse:
        """Return a 401 error response when credential verification fails."""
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
        """Return a 422 error response containing sanitized request validation details."""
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
        """Map Starlette HTTP exceptions to standardized ErrorResponse payloads."""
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
        """Log the exception type and return an opaque 500 error response without leaking internal details."""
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
