"""REST endpoints for the Duels microservice aligned with docs/openapi/duels.yaml."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from .campaigns import CAMPAIGN_STAGES
from .log_buffer import AuditLogBuffer
from .repository import DuelsRepository
from .schemas import (
    DuelActionRequest,
    DuelHistoryDetailResponse,
    DuelHistoryListResponse,
    DuelStateSnapshot,
    EncountersListResponse,
    HealthResponse,
    InternalLogEvent,
    InternalLogsResponse,
    StartDuelRequest,
)
from .security import (
    AuthenticatedUser,
    require_authenticated_user,
    require_internal_token,
)
from .service import DuelsService

router = APIRouter()


def _get_service(request: Request) -> DuelsService:
    return request.app.state.service


def _get_request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health(request: Request) -> HealthResponse:
    """Service liveness/readiness probe reporting SQLite and Redis connectivity."""
    repo: DuelsRepository = request.app.state.repo
    db_ok = await repo.ping_db()
    redis_ok = await repo.ping_redis()
    # Service remains operational for checkpoint recovery as long as SQLite is healthy;
    # report degraded if either datastore is unreachable.
    status_val = "ok" if (db_ok and redis_ok) else "degraded"
    return HealthResponse(
        status=status_val,
        service="duels",
        stages_count=len(CAMPAIGN_STAGES),
        db_connected=db_ok,
        redis_connected=redis_ok,
    )


@router.get("/encounters", response_model=EncountersListResponse, tags=["campaign"])
async def list_encounters(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> EncountersListResponse:
    """List linear campaign stages (stage_1..stage_8 Boss) with unlock status (US-17)."""
    service = _get_service(request)
    return await service.list_encounters(user=user)


@router.post(
    "/duels",
    response_model=DuelStateSnapshot,
    status_code=status.HTTP_201_CREATED,
    tags=["duels"],
)
async def start_duel(
    request: Request,
    body: StartDuelRequest,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> DuelStateSnapshot:
    """Start an unlocked encounter deploying 3 active + 2 reserve cards (US-18)."""
    service = _get_service(request)
    return await service.start_duel(
        user=user,
        encounter_id=body.encounter_id,
        active_instance_ids=[str(cid) for cid in body.active_instance_ids],
        reserve_instance_ids=[str(cid) for cid in body.reserve_instance_ids],
        request_id=_get_request_id(request),
    )


# Static /duels/active and /duels/history routes MUST precede /duels/{duel_id}.
@router.get("/duels/active", response_model=DuelStateSnapshot, tags=["duels"])
async def get_active_duel(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> DuelStateSnapshot:
    """Resume active duel from Redis AOF or SQLite crash-recovery checkpoint (US-25)."""
    service = _get_service(request)
    return await service.get_active_duel(user=user)


@router.get("/duels/history", response_model=DuelHistoryListResponse, tags=["history"])
async def list_duel_history(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> DuelHistoryListResponse:
    """List completed encounters for the authenticated player (US-23)."""
    service = _get_service(request)
    return await service.list_history(user=user)


@router.get(
    "/duels/history/{duel_id}",
    response_model=DuelHistoryDetailResponse,
    tags=["history"],
)
async def get_duel_history_detail(
    request: Request,
    duel_id: UUID,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> DuelHistoryDetailResponse:
    """Get detailed turn log, team used, damage stats, and reward for a past encounter (US-24)."""
    service = _get_service(request)
    return await service.get_history_detail(user=user, duel_id=str(duel_id))


@router.get("/duels/{duel_id}", response_model=DuelStateSnapshot, tags=["duels"])
async def get_duel(
    request: Request,
    duel_id: UUID,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> DuelStateSnapshot:
    """Get current state or final outcome snapshot for a duel (US-20)."""
    service = _get_service(request)
    return await service.get_duel(user=user, duel_id=str(duel_id))


@router.post(
    "/duels/{duel_id}/action", response_model=DuelStateSnapshot, tags=["duels"]
)
async def duel_action(
    request: Request,
    duel_id: UUID,
    body: DuelActionRequest,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> DuelStateSnapshot:
    """Perform ATTACK / SWAP_CARD / CHOOSE_CARD / ESCAPE turn action (US-19, US-21, US-22)."""
    service = _get_service(request)
    return await service.perform_action(
        user=user,
        duel_id=str(duel_id),
        action_payload=body.model_dump(mode="json", exclude_none=True),
        request_id=_get_request_id(request),
    )


@router.get(
    "/internal/logs",
    response_model=InternalLogsResponse,
    dependencies=[Depends(require_internal_token)],
    tags=["internal"],
)
async def internal_logs(
    request: Request,
    since_id: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
) -> InternalLogsResponse:
    """Internal endpoint polled periodically by the logger service."""
    log_buffer: AuditLogBuffer = request.app.state.log_buffer
    next_cursor, events = log_buffer.read_since(since_id=since_id, limit=limit)
    return InternalLogsResponse(
        next_cursor=next_cursor,
        events=[InternalLogEvent(**ev) for ev in events],
    )
