"""REST endpoints for Cards & Team service aligned with docs/openapi/cards_team.yaml."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, Request, UploadFile, status
from fastapi.responses import FileResponse

from .catalog import CardCatalog
from .config import Settings
from .log_buffer import AuditLogBuffer
from .repository import CardsTeamRepository
from .schemas import (
    AvatarUploadResponse,
    BattleContextResponse,
    CardCatalogItem,
    CatalogListResponse,
    CollectionResponse,
    GrantRewardRequest,
    GrantRewardResponse,
    HealthResponse,
    InitializeRequest,
    InitializeResponse,
    InternalLogEvent,
    InternalLogsResponse,
    PlayerProfileResponse,
    TeamRequest,
    TeamResponse,
    TeamSwapRequest,
    TeamValidationResponse,
)
from .security import (
    AuthenticatedUser,
    read_and_validate_avatar,
    require_authenticated_user,
    require_internal_token,
)
from .service import CardsTeamService

router = APIRouter()


def _get_service(request: Request) -> CardsTeamService:
    return request.app.state.service


def _get_request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health(request: Request) -> HealthResponse:
    """Service liveness and readiness probe."""
    catalog: CardCatalog = request.app.state.catalog
    repo: CardsTeamRepository = request.app.state.repo
    db_ok = await repo.ping()
    return HealthResponse(
        status="ok" if db_ok else "degraded",
        service="cards_team",
        catalog_cards_count=catalog.total_cards,
        collectible_cards_count=catalog.collectible_count,
        db_connected=db_ok,
    )


@router.get("/cards", response_model=CatalogListResponse, tags=["catalog"])
async def list_cards(
    request: Request,
    level: int | None = Query(default=None, ge=1, le=4),
    faction: Literal["DX", "SX"] | None = Query(default=None),
) -> CatalogListResponse:
    """List official cards from catalog.json with optional level/faction filters (US-10)."""
    service = _get_service(request)
    return service.list_catalog(level=level, faction=faction)


@router.get("/cards/{card_id}", response_model=CardCatalogItem, tags=["catalog"])
async def get_card(request: Request, card_id: str) -> CardCatalogItem:
    """Get full metadata and passive details for a single card (US-11)."""
    service = _get_service(request)
    return service.get_catalog_card(card_id)


@router.get("/cards/{card_id}/image", tags=["catalog"])
async def get_card_image(request: Request, card_id: str) -> FileResponse:
    """Serve the official JPEG artwork for a card (US-11)."""
    service = _get_service(request)
    image_path = service.get_card_image_path(card_id)
    return FileResponse(path=image_path, media_type="image/jpeg")


@router.post(
    "/player/initialize",
    response_model=InitializeResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["player"],
)
async def initialize_player(
    request: Request,
    body: InitializeRequest,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> InitializeResponse:
    """Choose player faction (DX/SX) and receive 5 random Lv.1 starter cards (US-06, US-08)."""
    service = _get_service(request)
    return await service.initialize_player(
        user=user,
        payload=body.model_dump(mode="json"),
        request_id=_get_request_id(request),
    )


@router.get("/player/profile", response_model=PlayerProfileResponse, tags=["player"])
async def get_player_profile(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> PlayerProfileResponse:
    """Return player profile, faction, stats, team readiness, and card history (US-03)."""
    service = _get_service(request)
    return await service.get_profile(user=user)


@router.put("/player/avatar", response_model=AvatarUploadResponse, tags=["player"])
async def upload_player_avatar(
    request: Request,
    file: UploadFile = File(...),
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> AvatarUploadResponse:
    """Upload a verified PNG/JPEG avatar up to 2 MiB (US-04)."""
    settings: Settings = request.app.state.settings
    service = _get_service(request)
    try:
        raw_bytes, content_type, extension = await read_and_validate_avatar(
            file,
            settings.avatar_max_bytes,
        )
    finally:
        await file.close()

    return await service.update_avatar(
        user=user,
        data=raw_bytes,
        content_type=content_type,
        extension=extension,
        request_id=_get_request_id(request),
    )


@router.get("/player/avatar", tags=["player"])
async def get_player_avatar(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> FileResponse:
    """Download the authenticated player's avatar binary (US-04)."""
    service = _get_service(request)
    avatar_path, content_type = await service.get_avatar(user=user)
    return FileResponse(path=avatar_path, media_type=content_type)


@router.get("/collection", response_model=CollectionResponse, tags=["collection"])
async def get_collection(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> CollectionResponse:
    """Return only the cards owned by the authenticated player (US-09)."""
    service = _get_service(request)
    return await service.get_collection(user=user)


@router.get("/team", response_model=TeamResponse, tags=["team"])
async def get_team(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> TeamResponse:
    """Return the player's currently saved team (US-14)."""
    service = _get_service(request)
    return await service.get_team(user=user)


@router.put("/team", response_model=TeamResponse, tags=["team"])
async def put_team(
    request: Request,
    body: TeamRequest,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> TeamResponse:
    """Create or replace the player's 5-card team (US-14, US-15, US-16)."""
    service = _get_service(request)
    candidate_ids = [str(cid) for cid in body.card_instance_ids]
    return await service.set_team(
        user=user,
        candidate_ids=candidate_ids,
        request_id=_get_request_id(request),
    )


@router.patch("/team/swap", response_model=TeamResponse, tags=["team"])
async def swap_team(
    request: Request,
    body: TeamSwapRequest,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> TeamResponse:
    """Swap a single card in the player's current team with another owned card (US-15)."""
    service = _get_service(request)
    return await service.swap_team_card(
        user=user,
        payload=body.model_dump(mode="json"),
        request_id=_get_request_id(request),
    )


@router.post("/team/validate", response_model=TeamValidationResponse, tags=["team"])
async def validate_team(
    request: Request,
    body: TeamRequest,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> TeamValidationResponse:
    """Validate a candidate team without saving, returning an explicit reason if invalid (US-16)."""
    service = _get_service(request)
    candidate_ids = [str(cid) for cid in body.card_instance_ids]
    return await service.validate_team(user=user, candidate_ids=candidate_ids)


@router.get(
    "/internal/players/{user_id}/battle-context",
    response_model=BattleContextResponse,
    dependencies=[Depends(require_internal_token)],
    tags=["internal"],
)
async def internal_battle_context(
    request: Request,
    user_id: UUID,
) -> BattleContextResponse:
    """Internal endpoint used by duels to fetch player faction and validated 5-card team."""
    service = _get_service(request)
    return await service.get_battle_context(user_id=str(user_id))


@router.post(
    "/internal/players/{user_id}/rewards",
    response_model=GrantRewardResponse,
    dependencies=[Depends(require_internal_token)],
    tags=["internal"],
)
async def internal_grant_reward(
    request: Request,
    user_id: UUID,
    body: GrantRewardRequest,
) -> GrantRewardResponse:
    """Internal endpoint used by duels to update stats and grant reward cards (US-12)."""
    service = _get_service(request)
    return await service.apply_reward(
        user_id=str(user_id),
        payload=body.model_dump(mode="json"),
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
    """Internal pull endpoint polled periodically by the logger service."""
    log_buffer: AuditLogBuffer = request.app.state.log_buffer
    next_cursor, events = log_buffer.read_since(since_id=since_id, limit=limit)
    return InternalLogsResponse(
        next_cursor=next_cursor,
        events=[InternalLogEvent(**ev) for ev in events],
    )
