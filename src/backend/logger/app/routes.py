"""REST endpoints for logger: GET /health, GET /logs, and POST /logs/poll-now."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response

from .config import Settings
from .poller import LogPoller
from .repository import LogRepositoryProtocol
from .schemas import (
    EVENT_TYPE_PATTERN,
    HealthResponse,
    LogsResponse,
    PollNowResponse,
    ServiceName,
    ServicePollStatus,
)
from .security import (
    AppError,
    AuthPrincipal,
    require_internal_token,
    resolve_logs_principal,
)

router = APIRouter()


@router.get("/health", response_model=HealthResponse)
async def healthcheck(request: Request, response: Response) -> HealthResponse:
    """Check MongoDB connectivity and return the latest poll status per service."""
    settings: Settings = request.app.state.settings
    repo: LogRepositoryProtocol = request.app.state.repo

    # Ping MongoDB first; only query poll_cursors if the database is reachable.
    mongodb_connected = await repo.ping()
    raw_states: dict[str, ServicePollStatus] = {}
    if mongodb_connected:
        try:
            raw_states = await repo.get_all_cursor_states()
        except Exception:
            mongodb_connected = False

    # Include every configured target (with default zeroed status if not yet polled),
    # plus any extra historical entries still stored in poll_cursors.
    services: dict[str, ServicePollStatus] = {}
    for svc in settings.poll_targets:
        services[svc] = raw_states.get(svc, ServicePollStatus())
    for svc, status_obj in raw_states.items():
        if svc not in services:
            services[svc] = status_obj

    # Return 503 when MongoDB is unreachable so container health checks wait for the DB.
    if not mongodb_connected:
        response.status_code = 503

    return HealthResponse(
        status="ok" if mongodb_connected else "degraded",
        service="logger",
        mongodb_connected=mongodb_connected,
        poll_interval_seconds=settings.poll_interval_seconds,
        services=services,
    )


@router.get("/logs", response_model=LogsResponse)
async def get_logs(
    request: Request,
    service: ServiceName | None = Query(default=None),
    event_type: str | None = Query(default=None, pattern=EVENT_TYPE_PATTERN),
    limit: int = Query(default=50, ge=1, le=100),
    principal: AuthPrincipal = Depends(resolve_logs_principal),
) -> LogsResponse:
    """Return stored logs; JWT callers see only their own logs, internal callers see all."""
    # Lock user queries to their own JWT 'sub' claim; internal callers get unfiltered audit access.
    match principal.kind:
        case "user":
            if not principal.user_id:
                raise AppError(
                    401, "UNAUTHORIZED", "Missing subject claim in bearer token."
                )
            scoped_user_id: str | None = principal.user_id
        case "internal":
            scoped_user_id = None
        case _:
            raise AppError(401, "UNAUTHORIZED", "Unsupported principal type.")

    repo: LogRepositoryProtocol = request.app.state.repo
    logs = await repo.query_logs(
        user_id=scoped_user_id,
        service=service,
        event_type=event_type,
        limit=limit,
    )
    return LogsResponse(count=len(logs), logs=logs)


@router.post(
    "/logs/poll-now",
    response_model=PollNowResponse,
    dependencies=[Depends(require_internal_token)],
)
async def poll_now(request: Request) -> PollNowResponse:
    """Run one poll cycle immediately across all targets (for internal use and Bruno tests)."""
    # Trigger one full serialized poll cycle and return how many new events were saved.
    poller: LogPoller = request.app.state.poller
    result = await poller.poll_once()
    return PollNowResponse(
        polled_services=result.polled_services,
        ingested=result.ingested,
    )
