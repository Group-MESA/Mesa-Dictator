"""Pydantic request and response schemas for Cards & Team."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Faction = Literal["DX", "SX"]
DuelOutcome = Literal["win", "loss", "escaped"]


class ErrorDetail(BaseModel):
    """Structured error payload included inside standard error responses."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str
    message: str
    details: dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    """Standard error response wrapper."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    error: ErrorDetail


class HealthResponse(BaseModel):
    """Response body for GET /health."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: Literal["ok", "degraded"]
    service: Literal["cards_team"] = "cards_team"
    catalog_cards_count: int = Field(ge=0)
    collectible_cards_count: int = Field(ge=0)
    db_connected: bool


class PassiveSkillSchema(BaseModel):
    """Passive skill schema for Level 3 and Boss cards."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str
    name: str
    effect_type: str
    value: int
    description: str


class CardCatalogItem(BaseModel):
    """Single card entry from the catalog, including Attack (ATK), Defense (DEF), and Hit Points (HP)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    card_id: str
    name: str
    country: str
    faction: Faction
    level: int = Field(ge=1, le=4)
    attack: int = Field(ge=1)
    defense: int = Field(ge=1)
    hp: int = Field(ge=1)
    charisma_pct: int = Field(ge=0)
    image_file: str
    image_url: str
    is_boss: bool = False
    obtainable: bool = True
    passive_skill: PassiveSkillSchema | None = None


class CatalogListResponse(BaseModel):
    """Response body for GET /cards."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: str
    count: int = Field(ge=0)
    cards: list[CardCatalogItem]


class OwnedCardItem(BaseModel):
    """Owned card instance enriched with catalog attributes such as Attack (ATK), Defense (DEF), and Hit Points (HP)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    instance_id: str
    card_id: str
    obtained_via: str
    obtained_at: datetime
    name: str
    country: str
    faction: Faction
    level: int = Field(ge=1, le=4)
    attack: int = Field(ge=1)
    defense: int = Field(ge=1)
    hp: int = Field(ge=1)
    charisma_pct: int = Field(ge=0)
    image_url: str
    is_boss: bool = False
    obtainable: bool = True
    passive_skill: PassiveSkillSchema | None = None


class PlayerStatsSchema(BaseModel):
    """Encounter statistics for a player."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    total_encounters: int = Field(default=0, ge=0)
    wins: int = Field(default=0, ge=0)
    losses: int = Field(default=0, ge=0)
    escapes: int = Field(default=0, ge=0)


class InitializeRequest(BaseModel):
    """Request body for POST /player/initialize."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    faction: Faction


class InitializeResponse(BaseModel):
    """Response body for POST /player/initialize."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str
    username: str | None = None
    faction: Faction
    initialized_at: datetime
    starter_cards: list[OwnedCardItem]


class PlayerProfileResponse(BaseModel):
    """Response body for GET /player/profile."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str
    username: str | None = None
    initialized: bool
    faction: Faction | None = None
    has_avatar: bool
    avatar_url: str | None = None
    stats: PlayerStatsSchema
    collection_count: int = Field(ge=0)
    team_size: int = Field(ge=0)
    team_valid: bool
    card_history: list[OwnedCardItem]
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AvatarUploadResponse(BaseModel):
    """Response body for PUT /player/avatar."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    avatar_url: str
    content_type: Literal["image/png", "image/jpeg"]
    size_bytes: int = Field(ge=1)
    updated_at: datetime


class CollectionResponse(BaseModel):
    """Response body for GET /collection."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    count: int = Field(ge=0)
    cards: list[OwnedCardItem]


class TeamRequest(BaseModel):
    """Request body for PUT /team and POST /team/validate."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    card_instance_ids: list[UUID] = Field(min_length=1, max_length=10)


class TeamSwapRequest(BaseModel):
    """Request body for PATCH /team/swap."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    remove_instance_id: UUID
    add_instance_id: UUID


class TeamResponse(BaseModel):
    """Response body for GET /team, PUT /team, and PATCH /team/swap."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    valid: bool
    reason: str | None = None
    size: int = Field(ge=0)
    card_instance_ids: list[str]
    cards: list[OwnedCardItem]
    updated_at: datetime | None = None


class TeamValidationResponse(BaseModel):
    """Response body for POST /team/validate."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    valid: bool
    reason: str | None = None
    code: str | None = None


class BattleContextResponse(BaseModel):
    """Response body for GET /internal/players/{user_id}/battle-context."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str
    username: str | None = None
    faction: Faction
    team_valid: Literal[True] = True
    team: list[OwnedCardItem]


class GrantRewardRequest(BaseModel):
    """Request body for POST /internal/players/{user_id}/rewards."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    duel_id: UUID
    outcome: DuelOutcome
    reward_card_id: str | None = None


class GrantRewardResponse(BaseModel):
    """Response body for POST /internal/players/{user_id}/rewards."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    duel_id: str
    outcome: DuelOutcome
    already_processed: bool
    stats: PlayerStatsSchema
    reward_card: OwnedCardItem | None = None


class InternalLogEvent(BaseModel):
    """Audit event exposed to the logger service."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    event_id: int = Field(ge=1)
    event_type: str = Field(min_length=1)
    timestamp: str
    level: str
    user_id: str | None = None
    request_id: str | None = None
    message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class InternalLogsResponse(BaseModel):
    """Response body for GET /internal/logs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    next_cursor: int = Field(ge=0)
    events: list[InternalLogEvent]
