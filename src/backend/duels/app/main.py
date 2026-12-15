"""FastAPI application setup, lifespan, middleware, and error handlers for duels."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .cards_client import CardsTeamClient, CardsTeamClientProtocol
from .catalog import CardCatalog
from .config import Settings, load_settings
from .log_buffer import AuditLogBuffer
from .repository import AsyncRedisStore, DuelsRepository, RedisStoreProtocol
from .routes import router
from .schemas import ErrorDetail, ErrorResponse
from .security import AppError
from .service import DuelsService

logger = logging.getLogger(__name__)

_SECURITY_HEADERS: dict[str, str] = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


def _resolve_request_id(request: Request) -> str:
    """Return a validated X-Request-ID from state or headers, or generate a Universally Unique Identifier version 4 (UUID4)."""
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
    """Strip internal fields from FastAPI validation errors using structural matching."""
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
    """Build a uniform JavaScript Object Notation (JSON) error response with X-Request-ID and security headers such as HTTP Strict Transport Security (HSTS)."""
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
        status_code=status_code, content=body.model_dump(mode="json")
    )
    response.headers["X-Request-ID"] = request_id
    for header_name, header_val in _SECURITY_HEADERS.items():
        response.headers[header_name] = header_val
    return response


def create_app(
    *,
    settings: Settings | None = None,
    catalog: CardCatalog | None = None,
    repo: DuelsRepository | None = None,
    redis_store: RedisStoreProtocol | None = None,
    cards_client: CardsTeamClientProtocol | None = None,
    log_buffer: AuditLogBuffer | None = None,
) -> FastAPI:
    """Create and configure the duels FastAPI application."""

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        """Initialize service dependencies on startup and close owned clients and databases on shutdown."""
        owns_repo = repo is None
        owns_client = cards_client is None

        active_settings: Settings | None = getattr(fastapi_app.state, "settings", None)
        if active_settings is None:
            active_settings = load_settings()
            fastapi_app.state.settings = active_settings

        if (
            getattr(fastapi_app.state, "jwt_public_key_pem", None) is None
            and active_settings.jwt_public_key_path.is_file()
        ):
            fastapi_app.state.jwt_public_key_pem = (
                active_settings.jwt_public_key_path.read_text(encoding="utf-8")
            )

        active_catalog: CardCatalog | None = getattr(fastapi_app.state, "catalog", None)
        if active_catalog is None:
            active_catalog = CardCatalog.from_file(active_settings.catalog_path)
            fastapi_app.state.catalog = active_catalog

        active_log_buffer: AuditLogBuffer | None = getattr(
            fastapi_app.state, "log_buffer", None
        )
        if active_log_buffer is None:
            active_log_buffer = AuditLogBuffer(
                max_events=active_settings.log_buffer_max_events
            )
            fastapi_app.state.log_buffer = active_log_buffer

        active_repo: DuelsRepository | None = getattr(fastapi_app.state, "repo", None)
        if active_repo is None:
            active_redis = redis_store or AsyncRedisStore(active_settings.redis_url)
            active_repo = DuelsRepository(
                sqlite_path=active_settings.sqlite_path,
                master_key=active_settings.db_master_key,
                redis_store=active_redis,
            )
            fastapi_app.state.repo = active_repo

        await active_repo.initialize()

        active_client: CardsTeamClientProtocol | None = getattr(
            fastapi_app.state, "cards_client", None
        )
        if active_client is None:
            active_client = CardsTeamClient(active_settings)
            fastapi_app.state.cards_client = active_client

        fastapi_app.state.service = DuelsService(
            catalog=active_catalog,
            repo=active_repo,
            cards_client=active_client,
            log_buffer=active_log_buffer,
        )

        try:
            yield
        finally:
            if owns_client:
                await active_client.close()
            if owns_repo:
                await active_repo.close()

    fastapi_app = FastAPI(
        title="Monster Tamers - Duels Service",
        version="1.0.0",
        lifespan=lifespan,
        # Disable FastAPI built-in telemetry to avoid incompatibility with opentelemetry-api 1.46.
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    if settings is not None:
        fastapi_app.state.settings = settings
        if settings.jwt_public_key_path.is_file():
            fastapi_app.state.jwt_public_key_pem = (
                settings.jwt_public_key_path.read_text(encoding="utf-8")
            )
    if catalog is not None:
        fastapi_app.state.catalog = catalog
    if repo is not None:
        fastapi_app.state.repo = repo
    if cards_client is not None:
        fastapi_app.state.cards_client = cards_client
    if log_buffer is not None:
        fastapi_app.state.log_buffer = log_buffer

    @fastapi_app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next):
        """Attach X-Request-ID and security headers (including HTTP Strict Transport Security (HSTS)) to every response."""
        request_id = _resolve_request_id(request)
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception as exc:
            logger.error(
                "Unhandled error (%s) for request_id=%s", type(exc).__name__, request_id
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

    @fastapi_app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        """Convert an AppError into a standardized JavaScript Object Notation (JSON) error response."""
        return _error_json_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
            details=exc.details,
            request=request,
        )

    @fastapi_app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        """Return a 422 JavaScript Object Notation (JSON) error response with sanitized request validation errors."""
        return _error_json_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details={"errors": _sanitize_validation_errors(exc.errors())},
            request=request,
        )

    @fastapi_app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        """Map a Starlette HTTPException into the standardized JavaScript Object Notation (JSON) error format."""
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
        """Log unexpected errors and return a generic 500 JavaScript Object Notation (JSON) error response."""
        request_id = _resolve_request_id(request)
        logger.error(
            "Unhandled error (%s) for request_id=%s", type(exc).__name__, request_id
        )
        return _error_json_response(
            status_code=500,
            code="INTERNAL_SERVER_ERROR",
            message="An internal server error occurred.",
            request=request,
        )

    fastapi_app.include_router(router)
    return fastapi_app


app = create_app()
