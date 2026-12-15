"""Unit tests for combat math, faction bonus, passives, campaign drops, and FSM."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from src.backend.duels.app.campaigns import CAMPAIGN_STAGES, get_stage, roll_reward_card
from src.backend.duels.app.catalog import CardCatalog
from src.backend.duels.app.combat import (
    apply_end_of_turn_passives,
    calculate_damage,
    recalculate_board_stats,
)
from src.backend.duels.app.fsm import apply_duel_action, build_initial_duel_state
from src.backend.duels.app.security import AppError

REPO_ROOT = Path(__file__).resolve().parents[5]


def _make_card_dict(catalog: CardCatalog, card_id: str) -> dict:
    card = catalog.get_card(card_id)
    assert card is not None
    return {
        "instance_id": str(uuid.uuid4()),
        "card_id": card.card_id,
        "name": card.name,
        "faction": card.faction,
        "level": card.level,
        "attack": card.attack,
        "defense": card.defense,
        "hp": card.hp,
        "charisma_pct": card.charisma_pct,
        "image_url": card.image_url,
        "passive_skill": card.passive_skill.to_dict() if card.passive_skill else None,
    }


def test_faction_bonus_applies_only_on_homogeneous_alive_table() -> None:
    catalog = CardCatalog.from_file(REPO_ROOT / "cards" / "catalog.json")
    stage = get_stage("stage_1")
    assert stage is not None

    # All 3 active cards DX + player faction DX -> +5% ATK active.
    dx_active = [
        _make_card_dict(catalog, "pinochet"),
        _make_card_dict(catalog, "duvalier"),
        _make_card_dict(catalog, "marcos"),
    ]
    reserve = [
        _make_card_dict(catalog, "ceausescu"),
        _make_card_dict(catalog, "tito"),
    ]
    state = build_initial_duel_state(
        user_id="user-1",
        player_faction="DX",
        stage=stage,
        active_cards=dx_active,
        reserve_cards=reserve,
        catalog=catalog,
    )
    assert state["player_faction_bonus_active"] is True
    # Charisma = 3 + 4 + 4 = 11%, DX faction bonus = +5% ATK => +16% ATK, +11% DEF.
    pinochet = state["player_active"][0]
    assert pinochet["effective_attack"] == round(22 * 1.16)
    assert pinochet["effective_defense"] == round(18 * 1.11)

    # Mixed table (2 DX + 1 SX) -> faction bonus MUST be False (+0%).
    mixed_active = [
        _make_card_dict(catalog, "pinochet"),  # DX
        _make_card_dict(catalog, "duvalier"),  # DX
        _make_card_dict(catalog, "ceausescu"),  # SX
    ]
    mixed_state = build_initial_duel_state(
        user_id="user-1",
        player_faction="DX",
        stage=stage,
        active_cards=mixed_active,
        reserve_cards=reserve,
        catalog=catalog,
    )
    assert mixed_state["player_faction_bonus_active"] is False
    # Charisma = 3 + 4 + 3 = 10%, faction bonus = 0%.
    assert mixed_state["player_active"][0]["effective_attack"] == round(22 * 1.10)

    # Once the sole SX card dies, the remaining alive table is homogeneous DX -> bonus turns ON!
    mixed_state["player_active"][2]["hp"] = 0
    mixed_state["player_active"][2]["alive"] = False
    recalculate_board_stats(mixed_state)
    assert mixed_state["player_faction_bonus_active"] is True


def test_sx_faction_bonus_and_all_lv3_and_boss_passives() -> None:
    catalog = CardCatalog.from_file(REPO_ROOT / "cards" / "catalog.json")
    boss_stage = get_stage("stage_8")
    assert boss_stage is not None

    # Test Hitler (+10% ATK aura), Mussolini (+10% DEF aura), Stalin (+15% ATK at <= 50% HP).
    active = [
        _make_card_dict(catalog, "hitler"),
        _make_card_dict(catalog, "mussolini"),
        _make_card_dict(catalog, "stalin"),
    ]
    reserve = [
        _make_card_dict(catalog, "mao_zedong"),
        _make_card_dict(catalog, "castro"),
    ]
    state = build_initial_duel_state(
        user_id="user-1",
        player_faction="SX",
        stage=boss_stage,
        active_cards=active,
        reserve_cards=reserve,
        catalog=catalog,
    )
    # Mixed DX/SX -> no faction bonus, charisma = 18 + 16 + 17 = 51%.
    # Hitler aura: +10% ATK; Mussolini aura: +10% DEF.
    stalin = state["player_active"][2]
    assert stalin["effective_attack"] == round(90 * (1 + (51 + 10) / 100.0))
    assert stalin["effective_defense"] == round(88 * (1 + (51 + 10) / 100.0))

    # Drop Stalin to <= 50% HP -> ORDINE_227 adds +15% personal ATK.
    stalin["hp"] = 47
    recalculate_board_stats(state)
    assert stalin["effective_attack"] == round(90 * (1 + (51 + 10 + 15) / 100.0))

    # Test Mao Zedong end-of-turn heal (+5 HP to lowest HP ally).
    sx_active = [
        _make_card_dict(catalog, "mao_zedong"),
        _make_card_dict(catalog, "stalin"),
        _make_card_dict(catalog, "castro"),
    ]
    sx_state = build_initial_duel_state(
        user_id="user-1",
        player_faction="SX",
        stage=boss_stage,
        active_cards=sx_active,
        reserve_cards=reserve,
        catalog=catalog,
    )
    assert sx_state["player_faction_bonus_active"] is True  # All SX!
    sx_state["player_active"][2]["hp"] = 30
    apply_end_of_turn_passives(sx_state, actor_side="player")
    assert sx_state["player_active"][2]["hp"] == 35

    # Test Boss Gabibbo SPLASH_SUPREMO (8 damage to highest-HP player active + 8 self-heal).
    sx_state["enemy_active"][0]["hp"] = 200  # Gabibbo damaged
    highest_before = sx_state["player_active"][1]["hp"]  # Stalin (94 HP)
    apply_end_of_turn_passives(sx_state, actor_side="enemy")
    assert sx_state["player_active"][1]["hp"] == highest_before - 8
    assert sx_state["enemy_active"][0]["hp"] == 208

    # Minimum damage is always >= 1.
    assert calculate_damage({"effective_attack": 1}, {"effective_defense": 500}) == 1


def test_fsm_wait_replacement_choose_card_swap_and_guaranteed_escape() -> None:
    catalog = CardCatalog.from_file(REPO_ROOT / "cards" / "catalog.json")
    stage_boss = get_stage("stage_8")
    assert stage_boss is not None

    # Weak Lv.1 team vs Boss Gabibbo triggers WaitReplacement immediately after AI attacks.
    active = [
        _make_card_dict(catalog, "pinochet"),
        _make_card_dict(catalog, "duvalier"),
        _make_card_dict(catalog, "salazar"),
    ]
    reserve = [
        _make_card_dict(catalog, "marcos"),
        _make_card_dict(catalog, "mobutu"),
    ]
    state = build_initial_duel_state(
        user_id="user-1",
        player_faction="DX",
        stage=stage_boss,
        active_cards=active,
        reserve_cards=reserve,
        catalog=catalog,
    )

    # SWAP_CARD triggers AI turn -> Gabibbo + Lv.3 one-shots a Lv.1 card -> WaitReplacement.
    swapped = apply_duel_action(
        state,
        {
            "action": "SWAP_CARD",
            "out_instance_id": active[0]["instance_id"],
            "in_instance_id": reserve[0]["instance_id"],
        },
    )
    assert swapped["fsm_state"] == "WaitReplacement"
    assert swapped["pending_replacements"] >= 1
    assert swapped["available_actions"] == ["CHOOSE_CARD", "ESCAPE"]

    # ATTACK is rejected while in WaitReplacement.
    with pytest.raises(AppError) as err:
        apply_duel_action(
            swapped,
            {
                "action": "ATTACK",
                "attacker_instance_id": swapped["player_active"][1]["instance_id"],
                "target_slot": 0,
            },
        )
    assert err.value.code == "REPLACEMENT_REQUIRED"

    # CHOOSE_CARD promotes an alive reserve card and transitions back to PlayerTurn (or next replacement).
    alive_res = next(c for c in swapped["player_reserve"] if c["alive"])
    after_choose = apply_duel_action(
        swapped,
        {"action": "CHOOSE_CARD", "in_instance_id": alive_res["instance_id"]},
    )
    assert after_choose["fsm_state"] in ("PlayerTurn", "WaitReplacement")

    # ESCAPE is 100% guaranteed in both PlayerTurn and WaitReplacement.
    escaped = apply_duel_action(after_choose, {"action": "ESCAPE"})
    assert escaped["fsm_state"] == "GameOver"
    assert escaped["outcome"] == "escaped"
    assert escaped["available_actions"] == []

    # Further actions after GameOver return 409.
    with pytest.raises(AppError) as fin_err:
        apply_duel_action(escaped, {"action": "ESCAPE"})
    assert fin_err.value.status_code == 409
    assert fin_err.value.code == "DUEL_ALREADY_FINISHED"


def test_reward_drops_never_include_boss_gabibbo() -> None:
    catalog = CardCatalog.from_file(REPO_ROOT / "cards" / "catalog.json")
    for stage in CAMPAIGN_STAGES:
        for _ in range(40):
            dropped = roll_reward_card(stage, catalog)
            assert dropped.card_id != "gabibbo"
            assert dropped.obtainable is True
            assert dropped.is_boss is False
