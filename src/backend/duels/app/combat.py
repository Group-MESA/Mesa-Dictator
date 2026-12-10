"""Combat math, homogeneous-table faction bonus, charisma, and Lv.3/Boss passives."""

from __future__ import annotations

from typing import Any, Literal


def _compute_side_bonuses(
    active_cards: list[dict[str, Any]],
    *,
    required_faction: str | None,
) -> tuple[bool, int, int, int, int, int]:
    """Compute (faction_bonus_active, faction_atk, faction_def, charisma, aura_atk, aura_def).

    Faction Bonus Rule:
    - Applies ONLY when all alive cards currently on the active table share the same
      orientation (DX or SX) — and for the player side, match their chosen faction.
    - DX homogeneous table: +5% ATK.
    - SX homogeneous table: +5% DEF.
    - Mixed table (both DX and SX alive): +0%.
    """
    alive_active = [card for card in active_cards if card["alive"]]
    if not alive_active:
        return False, 0, 0, 0, 0, 0

    factions_on_board = {card["faction"] for card in alive_active}
    faction_atk = 0
    faction_def = 0
    faction_bonus_active = False

    if len(factions_on_board) == 1:
        sole_faction = next(iter(factions_on_board))
        if required_faction is None or sole_faction == required_faction:
            faction_bonus_active = True
            match sole_faction:
                case "DX":
                    faction_atk = 5
                case "SX":
                    faction_def = 5

    team_charisma_pct = sum(int(card["charisma_pct"]) for card in alive_active)

    aura_atk = 0
    aura_def = 0
    for card in alive_active:
        match card.get("passive_skill"):
            case {"code": "PROPAGANDA_RADIOFONICA", "value": int(val)}:
                aura_atk += val
            case {"code": "FASCIO_LITTORIO", "value": int(val)}:
                aura_def += val
            case _:
                pass

    return (
        faction_bonus_active,
        faction_atk,
        faction_def,
        team_charisma_pct,
        aura_atk,
        aura_def,
    )


def _apply_effective_stats_to_side(
    active_cards: list[dict[str, Any]],
    reserve_cards: list[dict[str, Any]],
    *,
    required_faction: str | None,
) -> bool:
    """Recalculate effective_attack and effective_defense for one side's board and bench."""
    (
        faction_bonus_active,
        faction_atk,
        faction_def,
        team_charisma_pct,
        aura_atk,
        aura_def,
    ) = _compute_side_bonuses(active_cards, required_faction=required_faction)

    for card in active_cards:
        personal_atk = 0
        if card["alive"]:
            match card.get("passive_skill"):
                case {"code": "ORDINE_227", "value": int(val)} if card["hp"] <= (
                    card["max_hp"] * 0.5
                ):
                    personal_atk += val
                case _:
                    pass

        atk_pct = team_charisma_pct + faction_atk + aura_atk + personal_atk
        def_pct = team_charisma_pct + faction_def + aura_def
        card["effective_attack"] = max(
            1, round(card["base_attack"] * (1 + atk_pct / 100.0))
        )
        card["effective_defense"] = max(
            1, round(card["base_defense"] * (1 + def_pct / 100.0))
        )

    for card in reserve_cards:
        card["effective_attack"] = int(card["base_attack"])
        card["effective_defense"] = int(card["base_defense"])

    return faction_bonus_active


def recalculate_board_stats(state: dict[str, Any]) -> None:
    """Refresh faction bonus flags and effective stats for both player and enemy sides."""
    state["player_faction_bonus_active"] = _apply_effective_stats_to_side(
        state["player_active"],
        state["player_reserve"],
        required_faction=state["player_faction"],
    )
    state["enemy_faction_bonus_active"] = _apply_effective_stats_to_side(
        state["enemy_active"],
        state["enemy_reserve"],
        required_faction=None,
    )


def calculate_damage(attacker: dict[str, Any], defender: dict[str, Any]) -> int:
    """Canonical damage formula: max(1, round(attacker_atk_eff - defender_def_eff * 0.5))."""
    raw = attacker["effective_attack"] - (defender["effective_defense"] * 0.5)
    return max(1, round(raw))


def apply_end_of_turn_passives(
    state: dict[str, Any],
    *,
    actor_side: Literal["player", "enemy"],
) -> None:
    """Trigger end-of-turn passives (Mao Zedong heal, Boss Gabibbo drain) via match/case."""
    allied_active = (
        state["player_active"] if actor_side == "player" else state["enemy_active"]
    )
    opposing_active = (
        state["enemy_active"] if actor_side == "player" else state["player_active"]
    )

    for card in allied_active:
        if not card["alive"]:
            continue
        match card.get("passive_skill"):
            case {"code": "GUERRA_DI_POPOLO", "value": int(heal_amount)}:
                alive_allies = [c for c in allied_active if c["alive"]]
                if alive_allies:
                    target = min(alive_allies, key=lambda c: (c["hp"], c["slot"]))
                    healed = min(target["max_hp"] - target["hp"], heal_amount)
                    if healed > 0:
                        target["hp"] += healed
                        state["combat_log"].append(
                            {
                                "turn": state["turn"],
                                "actor": actor_side,
                                "action": "PASSIVE_HEAL",
                                "source": card["card_id"],
                                "target": target["card_id"],
                                "heal": healed,
                                "target_hp_left": target["hp"],
                            }
                        )
            case {"code": "SPLASH_SUPREMO", "value": int(drain_amount)}:
                alive_enemies = [c for c in opposing_active if c["alive"]]
                if alive_enemies:
                    target = max(alive_enemies, key=lambda c: (c["hp"], -c["slot"]))
                    dealt = min(target["hp"], drain_amount)
                    target["hp"] = max(0, target["hp"] - drain_amount)
                    target["alive"] = target["hp"] > 0
                    healed = min(card["max_hp"] - card["hp"], drain_amount)
                    card["hp"] += healed
                    state["combat_log"].append(
                        {
                            "turn": state["turn"],
                            "actor": actor_side,
                            "action": "PASSIVE_DRAIN",
                            "source": card["card_id"],
                            "target": target["card_id"],
                            "damage": dealt,
                            "heal": healed,
                            "target_hp_left": target["hp"],
                        }
                    )
            case _:
                pass

    recalculate_board_stats(state)
