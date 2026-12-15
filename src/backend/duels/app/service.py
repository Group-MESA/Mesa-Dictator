"""Service layer for campaigns, duel turns, rewards, and history."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from .campaigns import CAMPAIGN_STAGES, MAX_CAMPAIGN_STAGE, get_stage, roll_reward_card
from .cards_client import CardsTeamClientProtocol
from .catalog import CardCatalog
from .fsm import apply_duel_action, build_initial_duel_state
from .log_buffer import AuditLogBuffer
from .repository import DuelsRepository
from .schemas import (
    CardBattleState,
    DuelHistoryDetailResponse,
    DuelHistoryItem,
    DuelHistoryListResponse,
    DuelStateSnapshot,
    EncountersListResponse,
    EncounterSummary,
    EnemyCardPreview,
)
from .security import AppError, AuthenticatedUser


def _utc_now_iso() -> str:
    """Return the current Coordinated Universal Time (UTC) timestamp in International Organization for Standardization (ISO) 8601 format."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _to_snapshot(state: dict[str, Any]) -> DuelStateSnapshot:
    """Convert an internal duel state dictionary into a DuelStateSnapshot schema."""
    return DuelStateSnapshot(
        duel_id=str(state["duel_id"]),
        encounter_id=str(state["encounter_id"]),
        stage_number=int(state["stage_number"]),
        is_boss=bool(state["is_boss"]),
        fsm_state=state["fsm_state"],
        turn=int(state["turn"]),
        pending_replacements=int(state["pending_replacements"]),
        available_actions=list(state["available_actions"]),
        player_faction_bonus_active=bool(state["player_faction_bonus_active"]),
        enemy_faction_bonus_active=bool(state["enemy_faction_bonus_active"]),
        player_active=[CardBattleState(**c) for c in state["player_active"]],
        player_reserve=[CardBattleState(**c) for c in state["player_reserve"]],
        enemy_active=[CardBattleState(**c) for c in state["enemy_active"]],
        enemy_reserve=[CardBattleState(**c) for c in state["enemy_reserve"]],
        combat_log=list(state["combat_log"]),
        outcome=state.get("outcome"),
        reward_card=state.get("reward_card"),
        unlocked_stage=state.get("unlocked_stage"),
        updated_at=state["updated_at"],
    )


def _compute_combat_totals(combat_log: list[dict[str, Any]]) -> tuple[int, int]:
    """Compute total damage dealt and taken from the combat log."""
    dealt = 0
    taken = 0
    for entry in combat_log:
        match entry:
            case {"actor": "player", "damage": int(dmg)}:
                dealt += dmg
            case {"actor": "enemy", "damage": int(dmg)}:
                taken += dmg
            case _:
                pass
    return dealt, taken


def _build_history_record(state: dict[str, Any]) -> dict[str, Any]:
    """Assemble the immutable history document for a completed duel."""
    finished_at = _utc_now_iso()
    dealt, taken = _compute_combat_totals(state.get("combat_log", []))
    return {
        "duel_id": str(state["duel_id"]),
        "user_id": str(state["user_id"]),
        "encounter_id": str(state["encounter_id"]),
        "stage_number": int(state["stage_number"]),
        "encounter_name": str(state.get("encounter_name", state["encounter_id"])),
        "difficulty": state.get("difficulty", "easy"),
        "is_boss": bool(state["is_boss"]),
        "fsm_state": "GameOver",
        "turn": int(state["turn"]),
        "turns": int(state["turn"]),
        "pending_replacements": 0,
        "available_actions": [],
        "player_faction_bonus_active": bool(state["player_faction_bonus_active"]),
        "enemy_faction_bonus_active": bool(state["enemy_faction_bonus_active"]),
        "player_active": list(state["player_active"]),
        "player_reserve": list(state["player_reserve"]),
        "enemy_active": list(state["enemy_active"]),
        "enemy_reserve": list(state["enemy_reserve"]),
        "combat_log": list(state["combat_log"]),
        "outcome": state["outcome"],
        "total_damage_dealt": dealt,
        "total_damage_taken": taken,
        "reward_card": state.get("reward_card"),
        "unlocked_stage": state.get("unlocked_stage"),
        "started_at": state.get("started_at", finished_at),
        "finished_at": finished_at,
        "updated_at": finished_at,
    }


class DuelsService:
    """Coordinates duel gameplay, rewards, and persistence."""

    def __init__(
        self,
        *,
        catalog: CardCatalog,
        repo: DuelsRepository,
        cards_client: CardsTeamClientProtocol,
        log_buffer: AuditLogBuffer,
    ) -> None:
        """Initialize the service with the card catalog, repository, cards_team client, and audit log buffer."""
        self._catalog = catalog
        self._repo = repo
        self._cards_client = cards_client
        self._log_buffer = log_buffer
        self._user_locks: dict[str, asyncio.Lock] = {}

    def _get_user_lock(self, user_id: str) -> asyncio.Lock:
        """Return or create the per-user asyncio lock serializing duel mutations."""
        lock = self._user_locks.get(user_id)
        if lock is None:
            lock = asyncio.Lock()
            self._user_locks[user_id] = lock
        return lock

    async def list_encounters(
        self, *, user: AuthenticatedUser
    ) -> EncountersListResponse:
        """Return all 8 campaign stages annotated with unlock and completion flags."""
        progress = await self._repo.get_progress(user.user_id)
        highest = int(progress["highest_unlocked_stage"])
        completed_set = {int(s) for s in progress["completed_stages"]}

        summaries: list[EncounterSummary] = []
        for stage in CAMPAIGN_STAGES:
            enemy_previews: list[EnemyCardPreview] = []
            for card_id in stage.enemy_card_ids:
                card = self._catalog.get_card(card_id)
                if card is None:
                    raise AppError(
                        500, "CATALOG_MISMATCH", f"Unknown enemy card: {card_id}."
                    )
                enemy_previews.append(EnemyCardPreview(**card.to_summary()))

            summaries.append(
                EncounterSummary(
                    encounter_id=stage.encounter_id,
                    stage_number=stage.stage_number,
                    name=stage.name,
                    difficulty=stage.difficulty,
                    is_boss=stage.is_boss,
                    unlocked=stage.stage_number <= highest,
                    completed=stage.stage_number in completed_set,
                    repeatable=True,
                    escape_probability=stage.escape_probability,
                    reward_drop_rates=dict(stage.reward_drop_rates),
                    enemy_team=enemy_previews,
                )
            )

        return EncountersListResponse(
            highest_unlocked_stage=highest,
            encounters=summaries,
        )

    async def start_duel(
        self,
        *,
        user: AuthenticatedUser,
        encounter_id: str,
        active_instance_ids: list[str],
        reserve_instance_ids: list[str],
        request_id: str | None = None,
    ) -> DuelStateSnapshot:
        """Validate deployment against cards_team and initialize a new active duel."""
        stage = get_stage(encounter_id)
        if stage is None:
            raise AppError(
                status_code=404,
                code="ENCOUNTER_NOT_FOUND",
                message=f"Encounter '{encounter_id}' does not exist.",
            )

        async with self._get_user_lock(user.user_id):
            existing = await self._repo.get_active_duel_for_user(user.user_id)
            if existing is not None:
                raise AppError(
                    status_code=409,
                    code="ACTIVE_DUEL_EXISTS",
                    message="You already have an active duel in progress. Resume or escape it first.",
                    details={"active_duel_id": existing["duel_id"]},
                )

            progress = await self._repo.get_progress(user.user_id)
            highest = int(progress["highest_unlocked_stage"])
            if stage.stage_number > highest:
                raise AppError(
                    status_code=403,
                    code="ENCOUNTER_LOCKED",
                    message=f"Complete stage_{highest} before challenging {stage.encounter_id}.",
                    details={
                        "requested_stage": stage.stage_number,
                        "highest_unlocked_stage": highest,
                    },
                )

            battle_ctx = await self._cards_client.get_battle_context(user.user_id)
            team_by_id = {str(card["instance_id"]): card for card in battle_ctx["team"]}

            deployed_ids = list(active_instance_ids) + list(reserve_instance_ids)
            if len(set(deployed_ids)) != 5 or set(deployed_ids) != set(team_by_id):
                raise AppError(
                    status_code=422,
                    code="INVALID_DEPLOYMENT",
                    message="Deployment must partition your exact 5-card validated team into 3 active and 2 reserve cards.",
                )

            active_cards = [team_by_id[cid] for cid in active_instance_ids]
            reserve_cards = [team_by_id[cid] for cid in reserve_instance_ids]

            state = build_initial_duel_state(
                user_id=user.user_id,
                player_faction=str(battle_ctx["faction"]),
                stage=stage,
                active_cards=active_cards,
                reserve_cards=reserve_cards,
                catalog=self._catalog,
            )

            await self._repo.save_active_duel(state)

            self._log_buffer.record(
                event_type="DUEL_STARTED",
                user_id=user.user_id,
                request_id=request_id,
                message=f"Started {stage.encounter_id} (duel {state['duel_id']}).",
                metadata={
                    "duel_id": state["duel_id"],
                    "encounter_id": stage.encounter_id,
                    "stage_number": stage.stage_number,
                    "is_boss": stage.is_boss,
                },
            )

            return _to_snapshot(state)

    async def get_active_duel(self, *, user: AuthenticatedUser) -> DuelStateSnapshot:
        """Load the player's ongoing duel, recovering from the SQLite checkpoint if Redis misses."""
        state = await self._repo.get_active_duel_for_user(user.user_id)
        if state is None:
            raise AppError(
                status_code=404,
                code="NO_ACTIVE_DUEL",
                message="No active duel found for the authenticated player.",
            )
        return _to_snapshot(state)

    async def get_duel(
        self, *, user: AuthenticatedUser, duel_id: str
    ) -> DuelStateSnapshot:
        """Return an active or completed duel snapshot after verifying ownership."""
        found = await self._repo.get_duel_by_id(duel_id)
        if found is None:
            raise AppError(404, "DUEL_NOT_FOUND", f"Duel '{duel_id}' was not found.")
        _kind, owner_id, doc = found
        if owner_id != user.user_id:
            raise AppError(
                403, "NOT_DUEL_OWNER", "You do not have permission to view this duel."
            )
        return _to_snapshot(doc)

    async def perform_action(
        self,
        *,
        user: AuthenticatedUser,
        duel_id: str,
        action_payload: dict[str, Any],
        request_id: str | None = None,
    ) -> DuelStateSnapshot:
        """Apply a player action, persist state, and grant rewards/progression on GameOver."""
        async with self._get_user_lock(user.user_id):
            found = await self._repo.get_duel_by_id(duel_id)
            if found is None:
                raise AppError(
                    404, "DUEL_NOT_FOUND", f"Duel '{duel_id}' was not found."
                )

            kind, owner_id, state = found
            if owner_id != user.user_id:
                raise AppError(
                    403,
                    "NOT_DUEL_OWNER",
                    "You do not have permission to act in this duel.",
                )
            if kind == "history" or state.get("fsm_state") == "GameOver":
                raise AppError(
                    409,
                    "DUEL_ALREADY_FINISHED",
                    "This duel has already finished.",
                )

            updated_state = apply_duel_action(state, action_payload)

            if updated_state["fsm_state"] != "GameOver":
                await self._repo.save_active_duel(updated_state)
                self._log_buffer.record(
                    event_type="DUEL_TURN_ACTION",
                    user_id=user.user_id,
                    request_id=request_id,
                    message=f"Applied {action_payload.get('action')} in duel {duel_id}.",
                    metadata={
                        "duel_id": duel_id,
                        "action": action_payload.get("action"),
                        "fsm_state": updated_state["fsm_state"],
                        "turn": updated_state["turn"],
                    },
                )
                return _to_snapshot(updated_state)

            # GameOver: roll reward on win, unlock next stage, and archive duel.
            outcome = str(updated_state["outcome"])
            stage = get_stage(str(updated_state["encounter_id"]))
            if stage is None:
                raise AppError(
                    500, "STAGE_MISSING", "Encounter stage definition missing."
                )

            reward_card_id: str | None = None
            unlocked_stage: int | None = None

            if outcome == "win":
                rolled = roll_reward_card(stage, self._catalog)
                reward_card_id = rolled.card_id
                progress = await self._repo.get_progress(user.user_id)
                highest = int(progress["highest_unlocked_stage"])
                if stage.stage_number == highest and highest < MAX_CAMPAIGN_STAGE:
                    unlocked_stage = stage.stage_number + 1

            reward_resp = await self._cards_client.grant_reward(
                user_id=user.user_id,
                duel_id=duel_id,
                outcome=outcome,
                reward_card_id=reward_card_id,
            )

            updated_state["reward_card"] = reward_resp.get("reward_card")
            updated_state["unlocked_stage"] = unlocked_stage

            history_record = _build_history_record(updated_state)
            await self._repo.finalize_duel(
                state=updated_state, history_record=history_record
            )

            if outcome == "escaped":
                self._log_buffer.record(
                    event_type="DUEL_ESCAPED",
                    user_id=user.user_id,
                    request_id=request_id,
                    message=f"Player escaped duel {duel_id}.",
                    metadata={"duel_id": duel_id, "encounter_id": stage.encounter_id},
                )
            else:
                self._log_buffer.record(
                    event_type="DUEL_FINISHED",
                    user_id=user.user_id,
                    request_id=request_id,
                    message=f"Duel {duel_id} finished with outcome '{outcome}'.",
                    metadata={
                        "duel_id": duel_id,
                        "encounter_id": stage.encounter_id,
                        "outcome": outcome,
                        "reward_card_id": reward_card_id,
                    },
                )

            if unlocked_stage is not None:
                self._log_buffer.record(
                    event_type="STAGE_UNLOCKED",
                    user_id=user.user_id,
                    request_id=request_id,
                    message=f"Unlocked stage_{unlocked_stage}.",
                    metadata={"unlocked_stage": unlocked_stage, "duel_id": duel_id},
                )

            return _to_snapshot(updated_state)

    async def list_history(
        self, *, user: AuthenticatedUser, limit: int = 50
    ) -> DuelHistoryListResponse:
        """Return the player's most recent completed duels up to limit."""
        records = await self._repo.list_history(user.user_id, limit=limit)
        items = [
            DuelHistoryItem(
                duel_id=rec["duel_id"],
                encounter_id=rec["encounter_id"],
                stage_number=rec["stage_number"],
                encounter_name=rec["encounter_name"],
                difficulty=rec["difficulty"],
                is_boss=rec["is_boss"],
                outcome=rec["outcome"],
                turns=rec["turns"],
                total_damage_dealt=rec["total_damage_dealt"],
                total_damage_taken=rec["total_damage_taken"],
                reward_card=rec.get("reward_card"),
                unlocked_stage=rec.get("unlocked_stage"),
                started_at=rec["started_at"],
                finished_at=rec["finished_at"],
            )
            for rec in records
        ]
        return DuelHistoryListResponse(count=len(items), history=items)

    async def get_history_detail(
        self,
        *,
        user: AuthenticatedUser,
        duel_id: str,
    ) -> DuelHistoryDetailResponse:
        """Return full board state and combat log for a completed duel owned by the user."""
        found = await self._repo.get_history_record(duel_id)
        if found is None:
            raise AppError(
                404, "DUEL_NOT_FOUND", f"Completed duel '{duel_id}' was not found."
            )
        owner_id, rec = found
        if owner_id != user.user_id:
            raise AppError(
                403, "NOT_DUEL_OWNER", "You do not have permission to view this duel."
            )
        return DuelHistoryDetailResponse(
            duel_id=rec["duel_id"],
            encounter_id=rec["encounter_id"],
            stage_number=rec["stage_number"],
            encounter_name=rec["encounter_name"],
            difficulty=rec["difficulty"],
            is_boss=rec["is_boss"],
            outcome=rec["outcome"],
            turns=rec["turns"],
            total_damage_dealt=rec["total_damage_dealt"],
            total_damage_taken=rec["total_damage_taken"],
            reward_card=rec.get("reward_card"),
            unlocked_stage=rec.get("unlocked_stage"),
            started_at=rec["started_at"],
            finished_at=rec["finished_at"],
            player_active=[CardBattleState(**c) for c in rec["player_active"]],
            player_reserve=[CardBattleState(**c) for c in rec["player_reserve"]],
            enemy_active=[CardBattleState(**c) for c in rec["enemy_active"]],
            enemy_reserve=[CardBattleState(**c) for c in rec["enemy_reserve"]],
            combat_log=list(rec["combat_log"]),
        )
