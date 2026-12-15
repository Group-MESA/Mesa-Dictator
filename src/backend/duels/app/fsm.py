"""Duel Finite State Machine (FSM): Setup -> PlayerTurn / WaitReplacement -> GameOver."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from .campaigns import CampaignStage
from .catalog import CardCatalog, CatalogCard
from .combat import (
    apply_end_of_turn_passives,
    calculate_damage,
    recalculate_board_stats,
)
from .security import AppError


def _utc_now_iso() -> str:
    """Return the current Coordinated Universal Time (UTC) timestamp in International Organization for Standardization (ISO) 8601 format."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _make_player_battle_card(card: dict[str, Any], *, slot: int) -> dict[str, Any]:
    """Initialize a mutable player card battle state dictionary for the given slot."""
    return {
        "slot": slot,
        "instance_id": str(card["instance_id"]),
        "card_id": str(card["card_id"]),
        "name": str(card["name"]),
        "faction": str(card["faction"]),
        "level": int(card["level"]),
        "hp": int(card["hp"]),
        "max_hp": int(card["hp"]),
        "alive": True,
        "base_attack": int(card["attack"]),
        "base_defense": int(card["defense"]),
        "effective_attack": int(card["attack"]),
        "effective_defense": int(card["defense"]),
        "charisma_pct": int(card["charisma_pct"]),
        "image_url": str(card["image_url"]),
        "passive_skill": card.get("passive_skill"),
    }


def _make_enemy_battle_card(
    card: CatalogCard, *, slot: int, prefix: str
) -> dict[str, Any]:
    """Initialize a mutable enemy card battle state dictionary from a catalog card."""
    return {
        "slot": slot,
        "instance_id": f"{prefix}-{slot}-{card.card_id}",
        "card_id": card.card_id,
        "name": card.name,
        "faction": card.faction,
        "level": card.level,
        "hp": card.hp,
        "max_hp": card.hp,
        "alive": True,
        "base_attack": card.attack,
        "base_defense": card.defense,
        "effective_attack": card.attack,
        "effective_defense": card.defense,
        "charisma_pct": card.charisma_pct,
        "image_url": card.image_url,
        "passive_skill": card.passive_skill.to_dict() if card.passive_skill else None,
    }


def _count_alive(cards: list[dict[str, Any]]) -> int:
    """Count how many cards in the given list are still alive."""
    return sum(1 for card in cards if card["alive"])


def _compute_player_turn_actions(state: dict[str, Any]) -> list[str]:
    """Determine valid player actions during PlayerTurn (ATTACK, optional SWAP_CARD, ESCAPE)."""
    actions = ["ATTACK"]
    if (
        _count_alive(state["player_reserve"]) > 0
        and _count_alive(state["player_active"]) > 0
    ):
        actions.append("SWAP_CARD")
    actions.append("ESCAPE")
    return actions


def _count_pending_replacements(
    active_cards: list[dict[str, Any]], reserve_cards: list[dict[str, Any]]
) -> int:
    """Compute how many Knockout (KO) active slots can be filled by alive reserve cards."""
    ko_active = sum(1 for card in active_cards if not card["alive"])
    alive_reserve = _count_alive(reserve_cards)
    return min(ko_active, alive_reserve)


def _auto_promote_enemy_reserves(state: dict[str, Any]) -> None:
    """Move alive enemy reserve cards into Knockout (KO) active slots."""
    for active_idx, active_card in enumerate(state["enemy_active"]):
        if active_card["alive"]:
            continue
        replacement_idx = next(
            (
                idx
                for idx, res_card in enumerate(state["enemy_reserve"])
                if res_card["alive"]
            ),
            None,
        )
        if replacement_idx is None:
            break
        promoted = state["enemy_reserve"][replacement_idx]
        ko_card = active_card
        promoted["slot"] = active_idx
        ko_card["slot"] = replacement_idx
        state["enemy_active"][active_idx] = promoted
        state["enemy_reserve"][replacement_idx] = ko_card
        state["combat_log"].append(
            {
                "turn": state["turn"],
                "actor": "enemy",
                "action": "AUTO_REPLACE",
                "source": promoted["card_id"],
                "target": None,
                "slot": active_idx,
            }
        )
    recalculate_board_stats(state)


def _execute_ai_turn(state: dict[str, Any]) -> None:
    """Run the Artificial Intelligence (AI) turn: attack the lowest Hit Points (HP) player card and trigger passives."""
    recalculate_board_stats(state)
    alive_enemies = [c for c in state["enemy_active"] if c["alive"]]
    alive_players = [c for c in state["player_active"] if c["alive"]]

    if alive_enemies and alive_players:
        attacker = max(alive_enemies, key=lambda c: (c["effective_attack"], -c["slot"]))
        target = min(alive_players, key=lambda c: (c["hp"], c["slot"]))
        damage = calculate_damage(attacker, target)
        target["hp"] = max(0, target["hp"] - damage)
        target["alive"] = target["hp"] > 0
        state["combat_log"].append(
            {
                "turn": state["turn"],
                "actor": "enemy",
                "action": "ATTACK",
                "source": attacker["card_id"],
                "target": target["card_id"],
                "damage": damage,
                "target_hp_left": target["hp"],
            }
        )
        recalculate_board_stats(state)

    apply_end_of_turn_passives(state, actor_side="enemy")


def _finish_round_after_ai(state: dict[str, Any]) -> None:
    """Check win/loss conditions after the Artificial Intelligence (AI) turn and transition to WaitReplacement or next PlayerTurn."""
    enemy_alive_total = _count_alive(state["enemy_active"]) + _count_alive(
        state["enemy_reserve"]
    )
    player_alive_total = _count_alive(state["player_active"]) + _count_alive(
        state["player_reserve"]
    )

    match (enemy_alive_total, player_alive_total):
        case (0, _):
            state["fsm_state"] = "GameOver"
            state["outcome"] = "win"
            state["pending_replacements"] = 0
            state["available_actions"] = []
        case (_, 0):
            state["fsm_state"] = "GameOver"
            state["outcome"] = "loss"
            state["pending_replacements"] = 0
            state["available_actions"] = []
        case _:
            pending = _count_pending_replacements(
                state["player_active"], state["player_reserve"]
            )
            if pending > 0:
                state["fsm_state"] = "WaitReplacement"
                state["pending_replacements"] = pending
                state["available_actions"] = ["CHOOSE_CARD", "ESCAPE"]
            else:
                state["turn"] = int(state["turn"]) + 1
                state["fsm_state"] = "PlayerTurn"
                state["pending_replacements"] = 0
                state["available_actions"] = _compute_player_turn_actions(state)


def build_initial_duel_state(
    *,
    user_id: str,
    player_faction: str,
    stage: CampaignStage,
    active_cards: list[dict[str, Any]],
    reserve_cards: list[dict[str, Any]],
    catalog: CardCatalog,
) -> dict[str, Any]:
    """Build the initial duel Finite State Machine (FSM) state starting in PlayerTurn."""
    now_iso = _utc_now_iso()
    duel_id = str(uuid.uuid4())

    enemy_catalog_cards: list[CatalogCard] = []
    for cid in stage.enemy_card_ids:
        found = catalog.get_card(cid)
        if found is None:
            raise AppError(
                500, "CATALOG_MISMATCH", f"Stage references unknown card: {cid}."
            )
        enemy_catalog_cards.append(found)

    player_active = [
        _make_player_battle_card(card, slot=idx)
        for idx, card in enumerate(active_cards)
    ]
    player_reserve = [
        _make_player_battle_card(card, slot=idx)
        for idx, card in enumerate(reserve_cards)
    ]
    enemy_active = [
        _make_enemy_battle_card(card, slot=idx, prefix="enemy-active")
        for idx, card in enumerate(enemy_catalog_cards[:3])
    ]
    enemy_reserve = [
        _make_enemy_battle_card(card, slot=idx, prefix="enemy-reserve")
        for idx, card in enumerate(enemy_catalog_cards[3:5])
    ]

    state: dict[str, Any] = {
        "duel_id": duel_id,
        "user_id": user_id,
        "player_faction": player_faction,
        "encounter_id": stage.encounter_id,
        "stage_number": stage.stage_number,
        "encounter_name": stage.name,
        "difficulty": stage.difficulty,
        "is_boss": stage.is_boss,
        "fsm_state": "PlayerTurn",
        "turn": 1,
        "pending_replacements": 0,
        "available_actions": ["ATTACK", "SWAP_CARD", "ESCAPE"],
        "player_faction_bonus_active": False,
        "enemy_faction_bonus_active": False,
        "player_active": player_active,
        "player_reserve": player_reserve,
        "enemy_active": enemy_active,
        "enemy_reserve": enemy_reserve,
        "combat_log": [],
        "outcome": None,
        "reward_card": None,
        "unlocked_stage": None,
        "started_at": now_iso,
        "updated_at": now_iso,
    }
    recalculate_board_stats(state)
    state["available_actions"] = _compute_player_turn_actions(state)
    return state


def apply_duel_action(
    state: dict[str, Any], action_payload: dict[str, Any]
) -> dict[str, Any]:
    """Apply a player action and advance the duel Finite State Machine (FSM)."""
    fsm_state = state["fsm_state"]

    match (fsm_state, action_payload):
        case ("GameOver", _):
            raise AppError(
                status_code=409,
                code="DUEL_ALREADY_FINISHED",
                message="This duel has already finished.",
            )

        case ("PlayerTurn" | "WaitReplacement", {"action": "ESCAPE"}):
            # Escape always succeeds (100% guaranteed) and ends the duel with no reward.
            state["combat_log"].append(
                {
                    "turn": state["turn"],
                    "actor": "player",
                    "action": "ESCAPE",
                    "source": None,
                    "target": None,
                }
            )
            state["fsm_state"] = "GameOver"
            state["outcome"] = "escaped"
            state["pending_replacements"] = 0
            state["available_actions"] = []
            state["updated_at"] = _utc_now_iso()
            return state

        case (
            "PlayerTurn",
            {
                "action": "ATTACK",
                "attacker_instance_id": str(atk_id),
                "target_slot": int(slot),
            },
        ) if not isinstance(slot, bool) and 0 <= slot <= 2:
            attacker = next(
                (
                    c
                    for c in state["player_active"]
                    if c["instance_id"] == atk_id and c["alive"]
                ),
                None,
            )
            if attacker is None:
                raise AppError(
                    status_code=422,
                    code="INVALID_ATTACKER",
                    message="attacker_instance_id must reference an alive card in player_active.",
                )

            target = state["enemy_active"][slot]
            if not target["alive"]:
                raise AppError(
                    status_code=422,
                    code="INVALID_TARGET",
                    message=f"Enemy active slot {slot} is already KO.",
                )

            recalculate_board_stats(state)
            damage = calculate_damage(attacker, target)
            target["hp"] = max(0, target["hp"] - damage)
            target["alive"] = target["hp"] > 0
            state["combat_log"].append(
                {
                    "turn": state["turn"],
                    "actor": "player",
                    "action": "ATTACK",
                    "source": attacker["card_id"],
                    "target": target["card_id"],
                    "damage": damage,
                    "target_hp_left": target["hp"],
                }
            )
            recalculate_board_stats(state)
            apply_end_of_turn_passives(state, actor_side="player")

            enemy_alive_total = _count_alive(state["enemy_active"]) + _count_alive(
                state["enemy_reserve"]
            )
            if enemy_alive_total == 0:
                state["fsm_state"] = "GameOver"
                state["outcome"] = "win"
                state["pending_replacements"] = 0
                state["available_actions"] = []
                state["updated_at"] = _utc_now_iso()
                return state

            _auto_promote_enemy_reserves(state)
            _execute_ai_turn(state)
            _finish_round_after_ai(state)
            state["updated_at"] = _utc_now_iso()
            return state

        case (
            "PlayerTurn",
            {
                "action": "SWAP_CARD",
                "out_instance_id": str(out_id),
                "in_instance_id": str(in_id),
            },
        ):
            out_idx = next(
                (
                    idx
                    for idx, c in enumerate(state["player_active"])
                    if c["instance_id"] == out_id and c["alive"]
                ),
                None,
            )
            in_idx = next(
                (
                    idx
                    for idx, c in enumerate(state["player_reserve"])
                    if c["instance_id"] == in_id and c["alive"]
                ),
                None,
            )
            if out_idx is None or in_idx is None:
                raise AppError(
                    status_code=422,
                    code="INVALID_SWAP",
                    message="SWAP_CARD requires an alive active card and an alive reserve card.",
                )

            out_card = state["player_active"][out_idx]
            in_card = state["player_reserve"][in_idx]
            out_card["slot"] = in_idx
            in_card["slot"] = out_idx
            state["player_active"][out_idx] = in_card
            state["player_reserve"][in_idx] = out_card
            state["combat_log"].append(
                {
                    "turn": state["turn"],
                    "actor": "player",
                    "action": "SWAP_CARD",
                    "source": out_card["card_id"],
                    "target": in_card["card_id"],
                    "slot": out_idx,
                }
            )
            recalculate_board_stats(state)
            apply_end_of_turn_passives(state, actor_side="player")

            _execute_ai_turn(state)
            _finish_round_after_ai(state)
            state["updated_at"] = _utc_now_iso()
            return state

        case (
            "WaitReplacement",
            {"action": "CHOOSE_CARD", "in_instance_id": str(in_id)},
        ):
            ko_slot = next(
                (idx for idx, c in enumerate(state["player_active"]) if not c["alive"]),
                None,
            )
            res_idx = next(
                (
                    idx
                    for idx, c in enumerate(state["player_reserve"])
                    if c["instance_id"] == in_id and c["alive"]
                ),
                None,
            )
            if ko_slot is None or res_idx is None:
                raise AppError(
                    status_code=422,
                    code="INVALID_REPLACEMENT",
                    message="CHOOSE_CARD requires an alive card in player_reserve.",
                )

            ko_card = state["player_active"][ko_slot]
            chosen = state["player_reserve"][res_idx]
            chosen["slot"] = ko_slot
            ko_card["slot"] = res_idx
            state["player_active"][ko_slot] = chosen
            state["player_reserve"][res_idx] = ko_card
            state["combat_log"].append(
                {
                    "turn": state["turn"],
                    "actor": "player",
                    "action": "CHOOSE_CARD",
                    "source": chosen["card_id"],
                    "target": None,
                    "slot": ko_slot,
                }
            )
            recalculate_board_stats(state)

            pending = _count_pending_replacements(
                state["player_active"], state["player_reserve"]
            )
            if pending > 0:
                state["fsm_state"] = "WaitReplacement"
                state["pending_replacements"] = pending
                state["available_actions"] = ["CHOOSE_CARD", "ESCAPE"]
            else:
                state["turn"] = int(state["turn"]) + 1
                state["fsm_state"] = "PlayerTurn"
                state["pending_replacements"] = 0
                state["available_actions"] = _compute_player_turn_actions(state)

            state["updated_at"] = _utc_now_iso()
            return state

        case ("WaitReplacement", _):
            raise AppError(
                status_code=422,
                code="REPLACEMENT_REQUIRED",
                message="You must choose a replacement reserve card (CHOOSE_CARD) or ESCAPE.",
            )

        case _:
            raise AppError(
                status_code=422,
                code="INVALID_ACTION",
                message="Unsupported or malformed action payload for current FSM state.",
            )
