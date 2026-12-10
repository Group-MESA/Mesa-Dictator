#!/usr/bin/env python3
"""Minimal HTTPS stub of cards_team for isolated Duels Bruno component testing."""

from __future__ import annotations

import hmac
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, Header, HTTPException

app = FastAPI(
    title="Cards & Team Stub (Duels Component Tests)",
    telemetry={"tracing": False, "metrics": False, "logs": False},
)


def _load_state() -> tuple[str, dict[str, Any], list[str]]:
    token = os.environ["STUB_INTERNAL_TOKEN"]
    catalog_path = Path(os.environ["CATALOG_PATH"])
    raw_catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    by_id = {c["card_id"]: c for c in raw_catalog["cards"]}
    instance_ids = os.environ["STUB_TEAM_INSTANCE_IDS"].split(",")
    return token, by_id, instance_ids


def _check_token(provided: str | None, expected: str) -> None:
    if not provided or not hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise HTTPException(status_code=403, detail="Invalid internal token")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "cards_team_stub"}


@app.get("/internal/players/{user_id}/battle-context")
async def battle_context(
    user_id: str,
    x_internal_service_token: str | None = Header(
        default=None, alias="X-Internal-Service-Token"
    ),
) -> dict[str, Any]:
    expected, by_id, instance_ids = _load_state()
    _check_token(x_internal_service_token, expected)
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    # 5 sturdy cards so ATTACK + SWAP_CARD stay in PlayerTurn cleanly before ESCAPE.
    chosen_cards = ["hitler", "mussolini", "stalin", "mao_zedong", "castro"]
    team = []
    for inst_id, card_id in zip(instance_ids, chosen_cards, strict=True):
        c = by_id[card_id]
        team.append(
            {
                "instance_id": inst_id,
                "card_id": c["card_id"],
                "obtained_via": "starter",
                "obtained_at": now_iso,
                "name": c["name"],
                "country": c["country"],
                "faction": c["faction"],
                "level": c["level"],
                "attack": c["attack"],
                "defense": c["defense"],
                "hp": c["hp"],
                "charisma_pct": c["charisma_pct"],
                "image_url": f"/api/v1/cards/{c['card_id']}/image",
                "is_boss": False,
                "obtainable": True,
                "passive_skill": c.get("passive_skill"),
            }
        )
    return {
        "user_id": user_id,
        "username": "enrico_bruno",
        "faction": "DX",
        "team_valid": True,
        "team": team,
    }


@app.post("/internal/players/{user_id}/rewards")
async def grant_reward(
    user_id: str,
    payload: dict[str, Any],
    x_internal_service_token: str | None = Header(
        default=None, alias="X-Internal-Service-Token"
    ),
) -> dict[str, Any]:
    expected, by_id, _ = _load_state()
    _check_token(x_internal_service_token, expected)
    outcome = payload.get("outcome", "escaped")
    reward_card_id = payload.get("reward_card_id")
    reward_card = None
    if outcome == "win" and isinstance(reward_card_id, str) and reward_card_id in by_id:
        c = by_id[reward_card_id]
        reward_card = {
            "instance_id": str(uuid.uuid4()),
            "card_id": c["card_id"],
            "name": c["name"],
            "faction": c["faction"],
            "level": c["level"],
            "obtained_via": f"reward:{payload.get('duel_id')}",
        }
    return {
        "duel_id": payload.get("duel_id"),
        "outcome": outcome,
        "already_processed": False,
        "stats": {
            "total_encounters": 1,
            "wins": 1 if outcome == "win" else 0,
            "losses": 0,
            "escapes": 1 if outcome == "escaped" else 0,
        },
        "reward_card": reward_card,
    }


if __name__ == "__main__":
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=int(os.environ.get("STUB_PORT", "18003")),
        ssl_certfile=os.environ["TLS_CERT_PATH"],
        ssl_keyfile=os.environ["TLS_KEY_PATH"],
        log_level="warning",
    )
