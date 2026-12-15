"""Pydantic request and response schemas for the duels service."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

Faction = Literal["DX", "SX"]
FsmState = Literal["Setup", "PlayerTurn", "WaitReplacement", "GameOver"]
ActionType = Literal["ATTACK", "SWAP_CARD", "CHOOSE_CARD", "ESCAPE"]
DuelOutcome = Literal["win", "loss", "escaped"]
Difficulty = Literal["easy", "medium", "hard", "boss"]


class ErrorDetail(BaseModel):
    """Structured error payload inside ErrorResponse."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    code: str
    message: str
    details: dict[str, Any] | None = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    """Standard JavaScript Object Notation (JSON) error envelope returned by the service."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    error: ErrorDetail


class HealthResponse(BaseModel):
    """Health check response reporting SQLite and Redis status."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    status: Literal["ok", "degraded"]
    service: Literal["duels"] = "duels"
    stages_count: int = Field(ge=1)
    db_connected: bool
    redis_connected: bool


class EnemyCardPreview(BaseModel):
    """Summary of an enemy card displayed in campaign stage listings."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    card_id: str
    name: str
    faction: Faction
    level: int = Field(ge=1, le=4)
    attack: int = Field(ge=1)
    defense: int = Field(ge=1)
    hp: int = Field(ge=1)
    charisma_pct: int = Field(ge=0)
    is_boss: bool = False
    image_url: str
    passive_skill: dict[str, Any] | None = None


class EncounterSummary(BaseModel):
    """Campaign stage metadata with unlock, completion, and drop rates."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    encounter_id: str
    stage_number: int = Field(ge=1, le=8)
    name: str
    difficulty: Difficulty
    is_boss: bool
    unlocked: bool
    completed: bool
    repeatable: bool = True
    escape_probability: float = 1.0
    reward_drop_rates: dict[str, float]
    enemy_team: list[EnemyCardPreview]


class EncountersListResponse(BaseModel):
    """Response listing all campaign stages and player progression."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    highest_unlocked_stage: int = Field(ge=1, le=8)
    encounters: list[EncounterSummary]


class StartDuelRequest(BaseModel):
    """Payload to start a duel with 3 active and 2 reserve card instances."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    encounter_id: str = Field(min_length=1, max_length=64)
    active_instance_ids: list[UUID] = Field(min_length=3, max_length=3)
    reserve_instance_ids: list[UUID] = Field(min_length=2, max_length=2)


class DuelActionRequest(BaseModel):
    """Payload for a player turn action (ATTACK, SWAP_CARD, CHOOSE_CARD, or ESCAPE)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: ActionType
    attacker_instance_id: UUID | None = None
    target_slot: int | None = Field(default=None, ge=0, le=2)
    out_instance_id: UUID | None = None
    in_instance_id: UUID | None = None


class CardBattleState(BaseModel):
    """In-duel snapshot of a single active or reserve card."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    slot: int = Field(ge=0, le=2)
    instance_id: str
    card_id: str
    name: str
    faction: Faction
    level: int = Field(ge=1, le=4)
    hp: int = Field(ge=0)
    max_hp: int = Field(ge=1)
    alive: bool
    base_attack: int = Field(ge=1)
    base_defense: int = Field(ge=1)
    effective_attack: int = Field(ge=1)
    effective_defense: int = Field(ge=1)
    charisma_pct: int = Field(ge=0)
    image_url: str
    passive_skill: dict[str, Any] | None = None


class DuelStateSnapshot(BaseModel):
    """Serialized duel Finite State Machine (FSM) snapshot returned by duel endpoints."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    duel_id: str
    encounter_id: str
    stage_number: int = Field(ge=1, le=8)
    is_boss: bool
    fsm_state: FsmState
    turn: int = Field(ge=1)
    pending_replacements: int = Field(ge=0)
    available_actions: list[ActionType]
    player_faction_bonus_active: bool
    enemy_faction_bonus_active: bool
    player_active: list[CardBattleState]
    player_reserve: list[CardBattleState]
    enemy_active: list[CardBattleState]
    enemy_reserve: list[CardBattleState]
    combat_log: list[dict[str, Any]]
    outcome: DuelOutcome | None = None
    reward_card: dict[str, Any] | None = None
    unlocked_stage: int | None = None
    updated_at: datetime


class DuelHistoryItem(BaseModel):
    """Summary metadata for a completed duel in history listings."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    duel_id: str
    encounter_id: str
    stage_number: int = Field(ge=1, le=8)
    encounter_name: str
    difficulty: Difficulty
    is_boss: bool
    outcome: DuelOutcome
    turns: int = Field(ge=1)
    total_damage_dealt: int = Field(ge=0)
    total_damage_taken: int = Field(ge=0)
    reward_card: dict[str, Any] | None = None
    unlocked_stage: int | None = None
    started_at: datetime
    finished_at: datetime


class DuelHistoryListResponse(BaseModel):
    """Bounded list of a player's completed duels."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    count: int = Field(ge=0)
    history: list[DuelHistoryItem]


class DuelHistoryDetailResponse(DuelHistoryItem):
    """Detailed completed duel record including final board state and combat log."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    player_active: list[CardBattleState]
    player_reserve: list[CardBattleState]
    enemy_active: list[CardBattleState]
    enemy_reserve: list[CardBattleState]
    combat_log: list[dict[str, Any]]


class InternalLogEvent(BaseModel):
    """Single structured audit log event exposed to the logger service."""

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
    """Batch of audit events and cursor returned by GET /internal/logs."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    next_cursor: int = Field(ge=0)
    events: list[InternalLogEvent]
