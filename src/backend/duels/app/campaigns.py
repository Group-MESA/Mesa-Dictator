"""Linear 8-stage campaign definition including stage_8 Final Boss (Gabibbo Supremo)."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import Literal

from .catalog import CardCatalog, CatalogCard

Difficulty = Literal["easy", "medium", "hard", "boss"]
MAX_CAMPAIGN_STAGE = 8
ESCAPE_PROBABILITY = 1.0
_CSPRNG = secrets.SystemRandom()


@dataclass(frozen=True)
class CampaignStage:
    """Immutable definition of one encounter stage in the linear campaign."""

    encounter_id: str
    stage_number: int
    name: str
    difficulty: Difficulty
    enemy_card_ids: tuple[str, str, str, str, str]
    is_boss: bool
    reward_drop_rates: dict[str, float]
    escape_probability: float = ESCAPE_PROBABILITY


CAMPAIGN_STAGES: tuple[CampaignStage, ...] = (
    CampaignStage(
        encounter_id="stage_1",
        stage_number=1,
        name="Pattuglia di Confine",
        difficulty="easy",
        enemy_card_ids=("ceausescu", "mengistu", "salazar", "duvalier", "milosevic"),
        is_boss=False,
        reward_drop_rates={"level_1": 0.90, "level_2": 0.10, "level_3": 0.00},
    ),
    CampaignStage(
        encounter_id="stage_2",
        stage_number=2,
        name="Guarnigione Costiera",
        difficulty="easy",
        enemy_card_ids=("pinochet", "marcos", "mobutu", "gheddafi", "tito"),
        is_boss=False,
        reward_drop_rates={"level_1": 0.80, "level_2": 0.20, "level_3": 0.00},
    ),
    CampaignStage(
        encounter_id="stage_3",
        stage_number=3,
        name="Avamposto Interno",
        difficulty="easy",
        enemy_card_ids=("pinochet", "marcos", "ceausescu", "duvalier", "idi_amin"),
        is_boss=False,
        reward_drop_rates={"level_1": 0.70, "level_2": 0.30, "level_3": 0.00},
    ),
    CampaignStage(
        encounter_id="stage_4",
        stage_number=4,
        name="Linea del Fronte",
        difficulty="medium",
        enemy_card_ids=("tito", "gheddafi", "salazar", "franco", "pol_pot"),
        is_boss=False,
        reward_drop_rates={"level_1": 0.50, "level_2": 0.45, "level_3": 0.05},
    ),
    CampaignStage(
        encounter_id="stage_5",
        stage_number=5,
        name="Comando Regionale",
        difficulty="medium",
        enemy_card_ids=("pinochet", "tito", "castro", "kim_il_sung", "saddam_hussein"),
        is_boss=False,
        reward_drop_rates={"level_1": 0.35, "level_2": 0.55, "level_3": 0.10},
    ),
    CampaignStage(
        encounter_id="stage_6",
        stage_number=6,
        name="Stato Maggiore",
        difficulty="hard",
        enemy_card_ids=("salazar", "franco", "idi_amin", "saddam_hussein", "mussolini"),
        is_boss=False,
        reward_drop_rates={"level_1": 0.20, "level_2": 0.55, "level_3": 0.25},
    ),
    CampaignStage(
        encounter_id="stage_7",
        stage_number=7,
        name="Guardia Scelta",
        difficulty="hard",
        enemy_card_ids=("castro", "pol_pot", "kim_il_sung", "stalin", "hitler"),
        is_boss=False,
        reward_drop_rates={"level_1": 0.10, "level_2": 0.50, "level_3": 0.40},
    ),
    CampaignStage(
        encounter_id="stage_8",
        stage_number=8,
        name="BOSS FINALE: Il Gabibbo Supremo",
        difficulty="boss",
        enemy_card_ids=("gabibbo", "hitler", "mussolini", "stalin", "mao_zedong"),
        is_boss=True,
        reward_drop_rates={"level_1": 0.00, "level_2": 0.35, "level_3": 0.65},
    ),
)

STAGES_BY_ID: dict[str, CampaignStage] = {
    stage.encounter_id: stage for stage in CAMPAIGN_STAGES
}


def get_stage(encounter_id: str) -> CampaignStage | None:
    """Look up a campaign stage by encounter_id."""
    return STAGES_BY_ID.get(encounter_id)


def roll_reward_card(stage: CampaignStage, catalog: CardCatalog) -> CatalogCard:
    """Sample a collectible reward card according to the stage's drop rate table.

    Strictly excludes unobtainable/boss cards such as `gabibbo`.
    """
    r = _CSPRNG.random()
    p1 = stage.reward_drop_rates.get("level_1", 0.0)
    p2 = stage.reward_drop_rates.get("level_2", 0.0)

    if r < p1:
        chosen_level = 1
    elif r < p1 + p2:
        chosen_level = 2
    else:
        chosen_level = 3

    pool = catalog.obtainable_by_level(chosen_level)
    if not pool:
        pool = catalog.obtainable_by_level(1)
    return _CSPRNG.choice(pool)
