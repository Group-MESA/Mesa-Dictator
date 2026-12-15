"""Application Programming Interface (API) routes for the registration service."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Security, status
from fastapi.security import APIKeyHeader

from .log_buffer import (
    DEFAULT_LOG_LIMIT,
    EVENT_INTERNAL_AUTH_REJECTED,
    MAX_LOG_LIMIT,
)
from .schemas import (
    BloomFilterResponse,
    ErrorResponse,
    HealthResponse,
    InternalLogsResponse,
    RegisterRequest,
    RegisterResponse,
    VerifyCredentialsRequest,
    VerifyCredentialsResponse,
)
from .security import InvalidInternalTokenError, verify_internal_token
from .service import RegistrationService

router = APIRouter()

_INTERNAL_TOKEN_HEADER = APIKeyHeader(
    name="X-Internal-Service-Token",
    auto_error=False,
    scheme_name="InternalToken",
)


def _get_service(request: Request) -> RegistrationService:
    """Retrieve the RegistrationService instance from application state."""
    return request.app.state.service


def _get_request_id(request: Request) -> str | None:
    """Retrieve the request identifier set on request state by middleware."""
    raw = getattr(request.state, "request_id", None)
    return raw if isinstance(raw, str) and raw else None


async def _require_internal_service_token(
    request: Request,
    x_internal_service_token: Annotated[
        str | None, Security(_INTERNAL_TOKEN_HEADER)
    ] = None,
) -> None:
    """Verify the X-Internal-Service-Token header and record an audit warning on rejection."""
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
    """Return service health status."""
    return HealthResponse()


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
    summary="Register a new player account (US-01)",
)
async def register_account(
    payload: RegisterRequest,
    request: Request,
    service: Annotated[RegistrationService, Depends(_get_service)],
) -> RegisterResponse:
    """Create a new user account."""
    return await service.register_user(
        username=payload.username,
        password=payload.password,
        email=str(payload.email) if payload.email is not None else None,
        request_id=_get_request_id(request),
    )


@router.get(
    "/internal/bloom-filter",
    response_model=BloomFilterResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(_require_internal_service_token)],
    responses={403: {"model": ErrorResponse}},
    summary="Retrieve current username Bloom Filter snapshot",
)
async def get_bloom_filter(
    request: Request,
    service: Annotated[RegistrationService, Depends(_get_service)],
) -> BloomFilterResponse:
    """Return the current username Bloom Filter snapshot."""
    return await service.get_bloom_filter_snapshot(request_id=_get_request_id(request))


@router.post(
    "/internal/verify-credentials",
    response_model=VerifyCredentialsResponse,
    status_code=status.HTTP_200_OK,
    dependencies=[Depends(_require_internal_service_token)],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
    summary="Verify username and password against Argon2id+pepper hash",
)
async def verify_user_credentials(
    payload: VerifyCredentialsRequest,
    request: Request,
    service: Annotated[RegistrationService, Depends(_get_service)],
) -> VerifyCredentialsResponse:
    """Verify a user's password and confirm their Data Encryption Key (DEK) can be unwrapped."""
    return await service.verify_user_credentials(
        username=payload.username,
        password=payload.password,
        request_id=_get_request_id(request),
    )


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
    service: Annotated[RegistrationService, Depends(_get_service)],
    since_id: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=MAX_LOG_LIMIT)] = DEFAULT_LOG_LIMIT,
) -> InternalLogsResponse:
    """Return buffered audit log events strictly newer than since_id."""
    return service.get_logs(since_id=since_id, limit=limit)
