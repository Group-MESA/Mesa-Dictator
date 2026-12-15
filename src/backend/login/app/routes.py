"""Hypertext Transfer Protocol (HTTP) routes for the Login service."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Path, Query, Request, Security, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from .log_buffer import (
    DEFAULT_LOG_LIMIT,
    EVENT_INTERNAL_AUTH_REJECTED,
    MAX_LOG_LIMIT,
)
from .schemas import (
    ErrorResponse,
    HealthResponse,
    InternalLogsResponse,
    InternalSessionStatusResponse,
    JWKSResponse,
    LogoutResponse,
    SessionInfoResponse,
    TokenResponse,
)
from .security import (
    InvalidInternalTokenError,
    InvalidTokenError,
    verify_internal_token,
)
from .service import LoginService, UnsupportedGrantTypeError

router = APIRouter()

_BEARER_AUTH = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    bearerFormat="JWT",
)

_INTERNAL_TOKEN_HEADER = APIKeyHeader(
    name="X-Internal-Service-Token",
    auto_error=False,
    scheme_name="InternalToken",
)


def _get_service(request: Request) -> LoginService:
    """Retrieve the configured LoginService instance from application state."""
    return request.app.state.service


def _get_request_id(request: Request) -> str | None:
    """Read X-Request-ID set by the request middleware."""
    raw = getattr(request.state, "request_id", None)
    return raw if isinstance(raw, str) and raw else None


def _require_bearer_token(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Security(_BEARER_AUTH)
    ] = None,
) -> str:
    """Extract the Bearer token from the Authorization header."""
    match credentials:
        case HTTPAuthorizationCredentials(scheme=scheme, credentials=token) if (
            scheme.lower() == "bearer" and token.strip()
        ):
            return token.strip()
        case _:
            raise InvalidTokenError("Missing or invalid bearer token.")


async def _require_internal_service_token(
    request: Request,
    x_internal_service_token: Annotated[
        str | None, Security(_INTERNAL_TOKEN_HEADER)
    ] = None,
) -> None:
    """Verify X-Internal-Service-Token on internal routes and log failures."""
    expected = request.app.state.settings.internal_service_token
    if not verify_internal_token(x_internal_service_token, expected):
        log_buffer = getattr(request.app.state, "log_buffer", None)
        if log_buffer is not None:
            log_buffer.record(
                event_type=EVENT_INTERNAL_AUTH_REJECTED,
                level="WARNING",
                request_id=_get_request_id(request),
                message="Rejected internal endpoint call with invalid token.",
                metadata={"path": request.url.path},
            )
        raise InvalidInternalTokenError()


@router.get(
    "/health",
    response_model=HealthResponse,
    status_code=status.HTTP_200_OK,
    summary="Healthcheck",
)
async def healthcheck() -> HealthResponse:
    """Return the service liveness status."""
    return HealthResponse()


@router.post(
    "/token",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    responses={
        401: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        503: {"model": ErrorResponse},
    },
    summary="OAuth2 Password Grant login (US-02)",
)
async def issue_token(
    request: Request,
    service: Annotated[LoginService, Depends(_get_service)],
    username: Annotated[str, Form(min_length=3, max_length=24)],
    password: Annotated[str, Form(min_length=8, max_length=128)],
    grant_type: Annotated[str, Form()] = "password",
) -> TokenResponse:
    """Validate Open Authorization 2.0 (OAuth2) Password Grant credentials and return a Rivest-Shamir-Adleman (RSA) Signature with Secure Hash Algorithm 256-bit (SHA-256) (RS256) JSON Web Token (JWT)."""
    match grant_type.strip():
        case "password":
            pass
        case _:
            raise UnsupportedGrantTypeError()

    return await service.login(
        username=username,
        password=password,
        request_id=_get_request_id(request),
    )


@router.post(
    "/logout",
    response_model=LogoutResponse,
    status_code=status.HTTP_200_OK,
    responses={401: {"model": ErrorResponse}},
    summary="Revoke current JWT session on Redis (US-05)",
)
async def logout_session(
    request: Request,
    token: Annotated[str, Depends(_require_bearer_token)],
    service: Annotated[LoginService, Depends(_get_service)],
) -> LogoutResponse:
    """Revoke the caller's active JSON Web Token (JWT) session in Redis."""
    return await service.logout(
        token=token,
        request_id=_get_request_id(request),
    )


@router.get(
    "/session",
    response_model=SessionInfoResponse,
    status_code=status.HTTP_200_OK,
    responses={401: {"model": ErrorResponse}},
    summary="Inspect current active JWT session",
)
async def inspect_session(
    token: Annotated[str, Depends(_require_bearer_token)],
    service: Annotated[LoginService, Depends(_get_service)],
) -> SessionInfoResponse:
    """Return metadata about the caller's current active JSON Web Token (JWT) session."""
    return await service.get_session(token=token)


@router.get(
    "/.well-known/jwks.json",
    response_model=JWKSResponse,
    status_code=status.HTTP_200_OK,
    summary="Public RSA JWKS for distributed JWT verification",
)
async def get_jwks(
    service: Annotated[LoginService, Depends(_get_service)],
) -> JWKSResponse:
    """Expose the Rivest-Shamir-Adleman (RSA) public key in JSON Web Key Set (JWKS) format."""
    return service.get_jwks()


@router.get(
    "/internal/sessions/{jti}",
    response_model=InternalSessionStatusResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(_require_internal_service_token)],
    responses={
        403: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
    summary="Check whether a JWT ID is active or revoked",
)
async def get_internal_session_status(
    service: Annotated[LoginService, Depends(_get_service)],
    jti: Annotated[str, Path(min_length=1, max_length=128)],
) -> InternalSessionStatusResponse:
    """Check whether a JSON Web Token ID (jti) is active or revoked."""
    return await service.get_internal_session_status(jti=jti)


@router.get(
    "/internal/logs",
    response_model=InternalLogsResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(_require_internal_service_token)],
    responses={
        403: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
    summary="Internal endpoint polled periodically by logger",
)
async def get_internal_logs(
    service: Annotated[LoginService, Depends(_get_service)],
    since_id: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_LOG_LIMIT)] = DEFAULT_LOG_LIMIT,
) -> InternalLogsResponse:
    """Return buffered audit events newer than since_id."""
    return service.get_logs(since_id=since_id, limit=limit)
