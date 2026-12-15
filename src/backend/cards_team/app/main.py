"""FastAPI application setup, lifespan, middleware, and error handlers."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .catalog import CardCatalog
from .config import Settings, load_settings
from .log_buffer import AuditLogBuffer
from .repository import CardsTeamRepository
from .routes import router
from .schemas import ErrorDetail, ErrorResponse
from .security import AppError
from .service import CardsTeamService

logger = logging.getLogger(__name__)

_SECURITY_HEADERS: dict[str, str] = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


def _resolve_request_id(request: Request) -> str:
    """Return a valid X-Request-ID header or generate a new Universally Unique Identifier (UUID)."""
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
    """Strip raw input values from Pydantic errors before returning them."""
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
    """Build a standard JavaScript Object Notation (JSON) error response with HTTP Strict Transport Security (HSTS) and other security headers."""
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
    repo: CardsTeamRepository | None = None,
    log_buffer: AuditLogBuffer | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application, accepting dependency overrides for testing."""

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        """Initialize service dependencies on startup and close the database repository on shutdown."""
        owns_repo = repo is None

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
            active_catalog = CardCatalog.from_file(
                active_settings.catalog_path,
                active_settings.cards_img_dir,
            )
            fastapi_app.state.catalog = active_catalog

        active_log_buffer: AuditLogBuffer | None = getattr(
            fastapi_app.state, "log_buffer", None
        )
        if active_log_buffer is None:
            active_log_buffer = AuditLogBuffer(
                max_events=active_settings.log_buffer_max_events
            )
            fastapi_app.state.log_buffer = active_log_buffer

        active_repo: CardsTeamRepository | None = getattr(
            fastapi_app.state, "repo", None
        )
        if active_repo is None:
            active_repo = CardsTeamRepository(
                sqlite_path=active_settings.sqlite_path,
                avatars_dir=active_settings.avatars_dir,
                master_key=active_settings.db_master_key,
            )
            fastapi_app.state.repo = active_repo

        await active_repo.initialize()

        fastapi_app.state.service = CardsTeamService(
            catalog=active_catalog,
            repo=active_repo,
            log_buffer=active_log_buffer,
        )

        try:
            yield
        finally:
            if owns_repo:
                await active_repo.close()

    fastapi_app = FastAPI(
        title="Monster Tamers - Cards & Team Service",
        version="1.0.0",
        lifespan=lifespan,
        # Disable FastAPI's built-in telemetry to avoid an opentelemetry-api version clash.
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
    if log_buffer is not None:
        fastapi_app.state.log_buffer = log_buffer

    @fastapi_app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next):
        """Attach a request identifier and HTTP Strict Transport Security (HSTS) and hardening headers to every response."""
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
        """Convert domain AppError exceptions into structured error responses."""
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
        """Return a sanitized 422 response when Pydantic request validation fails."""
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
        """Map Hypertext Transfer Protocol (HTTP) exceptions to standardized error codes."""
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
            case 413:
                code = "PAYLOAD_TOO_LARGE"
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
        """Log unexpected exceptions and return a generic 500 error response."""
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


# Default Asynchronous Server Gateway Interface (ASGI) application for Uvicorn.
app = create_app()
