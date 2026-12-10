"""FastAPI app setup, startup/shutdown lifecycle, security headers, and error handlers."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import Settings, load_settings
from .poller import LogPoller
from .repository import LogRepositoryProtocol, MongoLogRepository
from .routes import router
from .sanitizer import sanitize_value
from .schemas import ErrorDetail, ErrorResponse
from .security import AppError

logger = logging.getLogger(__name__)

# Standard security headers added to every response (including error responses).
_SECURITY_HEADERS: dict[str, str] = {
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


def _resolve_request_id(request: Request) -> str:
    """Reuse a safe X-Request-ID header (no newlines) or generate a new UUID."""
    # First check request.state in case middleware already generated an ID for this request.
    existing = getattr(request.state, "request_id", None)
    if isinstance(existing, str) and existing:
        return existing
    raw_header = request.headers.get("X-Request-ID")
    if raw_header:
        cleaned = raw_header.strip()
        # Reject overly long values or CR/LF characters to prevent header injection.
        if 1 <= len(cleaned) <= 128 and "\n" not in cleaned and "\r" not in cleaned:
            return cleaned
    return str(uuid.uuid4())


def _error_json_response(
    *,
    status_code: int,
    code: str,
    message: str,
    request: Request,
    details: dict | None = None,
) -> JSONResponse:
    """Build a JSON error response in the project's standard ErrorResponse format."""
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
    # Attach X-Request-ID and security headers even when exception handlers bypass middleware.
    response.headers["X-Request-ID"] = request_id
    for header_name, header_val in _SECURITY_HEADERS.items():
        response.headers[header_name] = header_val
    return response


def create_app(
    settings: Settings | None = None,
    repo: LogRepositoryProtocol | None = None,
    poller: LogPoller | None = None,
) -> FastAPI:
    """Build the logger FastAPI app; tests can pass fake settings, repo, or poller."""

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        created_repo = False
        owns_poller = poller is None

        # 1. Load env settings at startup if tests did not inject a Settings instance.
        active_settings: Settings | None = getattr(fastapi_app.state, "settings", None)
        if active_settings is None:
            active_settings = load_settings()
            fastapi_app.state.settings = active_settings

        # 2. Cache the RSA public key in memory so JWT checks avoid reading disk per request.
        if (
            getattr(fastapi_app.state, "jwt_public_key_pem", None) is None
            and active_settings.jwt_public_key_path.is_file()
        ):
            fastapi_app.state.jwt_public_key_pem = (
                active_settings.jwt_public_key_path.read_text(encoding="utf-8")
            )

        # 3. Connect MongoDB repository unless a test double was already attached.
        active_repo: LogRepositoryProtocol | None = getattr(
            fastapi_app.state, "repo", None
        )
        if active_repo is None:
            active_repo = MongoLogRepository(
                mongo_uri=active_settings.mongo_uri,
                mongo_db=active_settings.mongo_db,
            )
            fastapi_app.state.repo = active_repo
            created_repo = True

        # 4. Try creating MongoDB indexes now, but do not crash startup if Mongo is still booting.
        try:
            await active_repo.ensure_indexes()
        except Exception as exc:
            logger.warning(
                "Deferred MongoDB index creation on startup: %s",
                type(exc).__name__,
            )

        # 5. Wire up the poller and start its background loop when enabled.
        active_poller: LogPoller | None = getattr(fastapi_app.state, "poller", None)
        if active_poller is None:
            active_poller = LogPoller(settings=active_settings, repo=active_repo)
            fastapi_app.state.poller = active_poller

        if active_settings.enable_background_poller:
            active_poller.start()

        try:
            yield
        finally:
            # On shutdown, stop the poller cleanly and close the MongoDB client we created.
            if owns_poller or active_settings.enable_background_poller:
                stop_fn = getattr(active_poller, "stop", None)
                if callable(stop_fn):
                    await stop_fn()
            if created_repo:
                await active_repo.close()

    fastapi_app = FastAPI(
        title="Monster Tamers - Logger Service",
        version="1.0.0",
        lifespan=lifespan,
        # Disable FastAPI native OpenTelemetry middleware:
        # 1) MESA uses its own pull-based logger service (GET /internal/logs);
        # 2) Prevents TypeError in fastapi==0.165.1 with opentelemetry-api==1.46.0.
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )

    # Pre-populate app.state when callers (such as unit tests) inject dependencies directly.
    if settings is not None:
        fastapi_app.state.settings = settings
        if settings.jwt_public_key_path.is_file():
            fastapi_app.state.jwt_public_key_pem = (
                settings.jwt_public_key_path.read_text(encoding="utf-8")
            )
    if repo is not None:
        fastapi_app.state.repo = repo
    if poller is not None:
        fastapi_app.state.poller = poller
    elif settings is not None and repo is not None:
        fastapi_app.state.poller = LogPoller(settings=settings, repo=repo)

    @fastapi_app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next):
        """Attach X-Request-ID and security headers, and hide details on 500 errors."""
        request_id = _resolve_request_id(request)
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception as exc:
            # Log only the exception class name and request_id so secrets/stacktraces stay private.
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

    @fastapi_app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        """Format AppError exceptions as a standard JSON ErrorResponse."""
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
        """Return 422 on invalid input after cleaning any secret values in validation errors."""
        # Clean exc.errors() so invalid input values containing tokens are never echoed back.
        return _error_json_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details={"errors": sanitize_value(exc.errors())},
            request=request,
        )

    @fastapi_app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request,
        exc: StarletteHTTPException,
    ) -> JSONResponse:
        """Map HTTP status codes (such as 404 or 405) to standard error codes."""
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
        """Catch unexpected crashes and return a generic 500 without leaking tracebacks."""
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


# Default ASGI app loaded by Uvicorn (`uvicorn app.main:app`).
app = create_app()
