"""Representational State Transfer (REST) endpoints for the Cards & Team service."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    File,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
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
    """Return the CardsTeamService instance stored on application state."""
    return request.app.state.service


def _get_request_id(request: Request) -> str | None:
    """Return the correlation request identifier attached by middleware."""
    return getattr(request.state, "request_id", None)


@router.get("/health", response_model=HealthResponse, tags=["system"])
async def health(request: Request) -> HealthResponse:
    """Return service health, catalog counts, and database connectivity status."""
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


@lru_cache(maxsize=64)
def _read_card_image_bytes(image_path: Path) -> bytes:
    """Read and cache static card Joint Photographic Experts Group (JPEG) artwork using a Least Recently Used (LRU) cache."""
    return image_path.read_bytes()


@router.get("/cards", response_model=CatalogListResponse, tags=["catalog"])
async def list_cards(
    request: Request,
    level: int | None = Query(default=None, ge=1, le=4),
    faction: Literal["DX", "SX"] | None = Query(default=None),
) -> Response:
    """List catalog cards with optional level and faction filters using cached JavaScript Object Notation (JSON) responses."""
    cache: dict[tuple[int | None, str | None], bytes] | None = getattr(
        request.app.state, "catalog_json_cache", None
    )
    if cache is None:
        cache = {}
        request.app.state.catalog_json_cache = cache
    key = (level, faction)
    cached_bytes = cache.get(key)
    if cached_bytes is None:
        service = _get_service(request)
        payload = service.list_catalog(level=level, faction=faction)
        cached_bytes = payload.model_dump_json().encode("utf-8")
        cache[key] = cached_bytes
    return Response(
        content=cached_bytes,
        media_type="application/json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/cards/{card_id}", response_model=CardCatalogItem, tags=["catalog"])
async def get_card(request: Request, card_id: str) -> Response:
    """Return metadata for a single catalog card using a cached JavaScript Object Notation (JSON) response."""
    cache: dict[str, bytes] | None = getattr(
        request.app.state, "card_detail_json_cache", None
    )
    if cache is None:
        cache = {}
        request.app.state.card_detail_json_cache = cache
    cached_bytes = cache.get(card_id)
    if cached_bytes is None:
        service = _get_service(request)
        payload = service.get_catalog_card(card_id)
        cached_bytes = payload.model_dump_json().encode("utf-8")
        cache[card_id] = cached_bytes
    return Response(
        content=cached_bytes,
        media_type="application/json",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@router.get("/cards/{card_id}/image", tags=["catalog"])
async def get_card_image(request: Request, card_id: str) -> Response:
    """Serve the Joint Photographic Experts Group (JPEG) artwork for a catalog card from the memory cache."""
    service = _get_service(request)
    image_path = service.get_card_image_path(card_id)
    return Response(
        content=_read_card_image_bytes(image_path),
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=3600"},
    )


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
    """Set the player's faction (DX or SX) and grant 5 random Level 1 starter cards."""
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
    """Return the player's profile, encounter statistics, team status, and card history."""
    service = _get_service(request)
    return await service.get_profile(user=user)


@router.put("/player/avatar", response_model=AvatarUploadResponse, tags=["player"])
async def upload_player_avatar(
    request: Request,
    file: UploadFile = File(...),
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> AvatarUploadResponse:
    """Upload a Portable Network Graphics (PNG) or Joint Photographic Experts Group (JPEG) player avatar."""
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
    """Download the authenticated player's avatar."""
    service = _get_service(request)
    avatar_path, content_type = await service.get_avatar(user=user)
    return FileResponse(path=avatar_path, media_type=content_type)


@router.get("/collection", response_model=CollectionResponse, tags=["collection"])
async def get_collection(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> CollectionResponse:
    """Return all cards owned by the authenticated player."""
    service = _get_service(request)
    return await service.get_collection(user=user)


@router.get("/team", response_model=TeamResponse, tags=["team"])
async def get_team(
    request: Request,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> TeamResponse:
    """Return the player's saved team."""
    service = _get_service(request)
    return await service.get_team(user=user)


@router.put("/team", response_model=TeamResponse, tags=["team"])
async def put_team(
    request: Request,
    body: TeamRequest,
    user: AuthenticatedUser = Depends(require_authenticated_user),
) -> TeamResponse:
    """Create or replace the player's 5-card team."""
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
    """Swap one card in the player's team with another owned card."""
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
    """Validate a candidate team without saving it."""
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
    """Return player faction and validated team for the duels service."""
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
    """Update duel statistics and grant an optional reward card."""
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
    """Return buffered audit logs for the logger service."""
    log_buffer: AuditLogBuffer = request.app.state.log_buffer
    next_cursor, events = log_buffer.read_since(since_id=since_id, limit=limit)
    return InternalLogsResponse(
        next_cursor=next_cursor,
        events=[InternalLogEvent(**ev) for ev in events],
    )
