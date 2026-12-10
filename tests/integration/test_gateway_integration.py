"""End-to-end pytest integration suite targeting the live API Gateway."""

from __future__ import annotations

import os
import ssl
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

pytestmark = pytest.mark.live

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_URL = os.environ.get("GATEWAY_BASE_URL", "https://localhost:8443").rstrip("/")
CA_CERT_PATH = Path(os.environ.get("CA_CERT_PATH", REPO_ROOT / "secrets" / "ca.crt"))
AVATAR_PNG_PATH = (
    REPO_ROOT / "tests" / "integration" / "bruno" / "fixtures" / "avatar.png"
)


@pytest.fixture(scope="module")
def gateway_client() -> Iterator[httpx.Client]:
    """HTTPX client verifying TLS against the project root CA."""
    assert CA_CERT_PATH.is_file(), (
        f"Missing CA cert at {CA_CERT_PATH}. Run ./scripts/generate_secrets.sh first."
    )
    ssl_ctx = ssl.create_default_context(cafile=str(CA_CERT_PATH))
    with httpx.Client(base_url=BASE_URL, verify=ssl_ctx, timeout=15.0) as client:
        yield client


def _register_and_login(
    client: httpx.Client,
    *,
    prefix: str = "int",
    password: str = "IntTest!Pass2026",
) -> dict[str, Any]:
    """Register a unique user through Gateway and return credentials, headers, and user_id."""
    username = f"{prefix}_{uuid.uuid4().hex[:10]}"
    reg = client.post(
        "/api/v1/auth/register",
        json={
            "username": username,
            "password": password,
            "email": f"{username}@example.com",
        },
    )
    assert reg.status_code == 201, reg.text
    user_id = reg.json()["user_id"]

    tok = client.post(
        "/api/v1/auth/token",
        data={"username": username, "password": password},
    )
    assert tok.status_code == 200, tok.text
    token = tok.json()["access_token"]
    return {
        "username": username,
        "password": password,
        "user_id": user_id,
        "access_token": token,
        "headers": {"Authorization": f"Bearer {token}"},
    }


def _setup_ready_player(
    client: httpx.Client,
    *,
    faction: str = "DX",
    prefix: str = "plr",
) -> dict[str, Any]:
    """Create a user, initialize faction/starter cards, and save a 5-card team."""
    user = _register_and_login(client, prefix=prefix)
    init = client.post(
        "/api/v1/player/initialize",
        json={"faction": faction},
        headers=user["headers"],
    )
    assert init.status_code == 201, init.text
    starters = init.json()["starter_cards"]
    assert len(starters) == 5
    starter_ids = [card["instance_id"] for card in starters]

    team = client.put(
        "/api/v1/team",
        json={"card_instance_ids": starter_ids},
        headers=user["headers"],
    )
    assert team.status_code == 200, team.text
    assert team.json()["valid"] is True

    user["starter_ids"] = starter_ids
    return user


def _play_duel_to_finish(
    client: httpx.Client,
    *,
    headers: dict[str, str],
    duel_id: str,
    initial_state: dict[str, Any],
    max_steps: int = 80,
) -> dict[str, Any]:
    """Drive a duel through the Gateway FSM until GameOver."""
    state = initial_state
    for _ in range(max_steps):
        match state:
            case {"fsm_state": "GameOver"}:
                return state
            case {"fsm_state": "WaitReplacement", "player_reserve": list(reserve)}:
                alive_reserve = next((c for c in reserve if c.get("alive")), None)
                assert alive_reserve is not None
                res = client.post(
                    f"/api/v1/duels/{duel_id}/action",
                    json={
                        "action": "CHOOSE_CARD",
                        "in_instance_id": alive_reserve["instance_id"],
                    },
                    headers=headers,
                )
                assert res.status_code == 200, res.text
                state = res.json()
            case {
                "fsm_state": "PlayerTurn",
                "player_active": list(p_active),
                "enemy_active": list(e_active),
            }:
                attacker = max(
                    (c for c in p_active if c.get("alive")),
                    key=lambda c: c.get("effective_attack", 0),
                )
                target = min(
                    (c for c in e_active if c.get("alive")),
                    key=lambda c: c.get("hp", 9999),
                )
                res = client.post(
                    f"/api/v1/duels/{duel_id}/action",
                    json={
                        "action": "ATTACK",
                        "attacker_instance_id": attacker["instance_id"],
                        "target_slot": target["slot"],
                    },
                    headers=headers,
                )
                assert res.status_code == 200, res.text
                state = res.json()
            case _:
                raise AssertionError(f"Unexpected duel state: {state}")
    raise AssertionError(f"Duel {duel_id} did not finish within {max_steps} steps.")


def test_gateway_health_security_headers_and_boundaries(
    gateway_client: httpx.Client,
) -> None:
    """Gateway exposes /health with security headers and keeps logger/internal routes isolated."""
    health = gateway_client.get("/health", headers={"X-Request-ID": "req-pytest-01"})
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "service": "gateway"}
    assert health.headers["x-request-id"] == "req-pytest-01"
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"
    assert "max-age=" in health.headers["strict-transport-security"]

    # Acyclic DAG invariant: gateway never proxies logger endpoints.
    assert gateway_client.get("/logs").status_code == 404
    assert gateway_client.get("/api/v1/logs").status_code == 404

    # Internal log buffer requires a valid X-Internal-Service-Token.
    assert gateway_client.get("/internal/logs").status_code == 403
    assert (
        gateway_client.get(
            "/internal/logs", headers={"X-Internal-Service-Token": "wrong-token"}
        ).status_code
        == 403
    )


def test_auth_register_login_session_and_revocation(
    gateway_client: httpx.Client,
) -> None:
    """Verify registration, duplicate rejection, Bloom miss, login, and JWT logout revocation."""
    user = _register_and_login(gateway_client, prefix="auth")

    # Duplicate registration -> 409.
    dup = gateway_client.post(
        "/api/v1/auth/register",
        json={
            "username": user["username"],
            "password": user["password"],
            "email": "dup@example.com",
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "USERNAME_ALREADY_EXISTS"

    # Wrong password -> 401.
    wrong_pw = gateway_client.post(
        "/api/v1/auth/token",
        data={"username": user["username"], "password": "WrongPassword!999"},
    )
    assert wrong_pw.status_code == 401

    # Unknown username (Bloom filter miss path) -> 401.
    unknown = gateway_client.post(
        "/api/v1/auth/token",
        data={
            "username": f"nobody_{uuid.uuid4().hex[:8]}",
            "password": "SomePassword!123",
        },
    )
    assert unknown.status_code == 401

    # Active session works before logout.
    sess = gateway_client.get("/api/v1/auth/session", headers=user["headers"])
    assert sess.status_code == 200
    assert sess.json()["user_id"] == user["user_id"]

    # Logout revokes jti on login-redis; gateway must block subsequent calls with 401.
    logout = gateway_client.post("/api/v1/auth/logout", headers=user["headers"])
    assert logout.status_code == 200

    assert (
        gateway_client.get("/api/v1/auth/session", headers=user["headers"]).status_code
        == 401
    )
    assert (
        gateway_client.get(
            "/api/v1/player/profile", headers=user["headers"]
        ).status_code
        == 401
    )
    assert (
        gateway_client.get("/api/v1/encounters", headers=user["headers"]).status_code
        == 401
    )


def test_player_init_avatar_catalog_collection_and_team_isolation(
    gateway_client: httpx.Client,
) -> None:
    """Verify catalog, avatar magic-bytes validation, collection, and cross-user team isolation."""
    catalog = gateway_client.get("/api/v1/cards")
    assert catalog.status_code == 200
    assert catalog.json()["count"] == 21

    boss = gateway_client.get("/api/v1/cards/gabibbo")
    assert boss.status_code == 200
    assert boss.json()["is_boss"] is True
    assert boss.json()["obtainable"] is False

    boss_img = gateway_client.get("/api/v1/cards/gabibbo/image")
    assert boss_img.status_code == 200
    assert "image/jpeg" in boss_img.headers["content-type"]
    assert len(boss_img.content) > 100

    user_a = _setup_ready_player(gateway_client, faction="DX", prefix="team_a")
    user_b = _setup_ready_player(gateway_client, faction="SX", prefix="team_b")

    # Reject fake PNG file (invalid magic bytes).
    bad_avatar = gateway_client.put(
        "/api/v1/player/avatar",
        files={"file": ("fake.png", b"not-a-real-image", "image/png")},
        headers=user_a["headers"],
    )
    assert bad_avatar.status_code == 400
    assert bad_avatar.json()["error"]["code"] == "INVALID_AVATAR_IMAGE"

    # Accept valid PNG and serve it back.
    png_bytes = AVATAR_PNG_PATH.read_bytes()
    ok_avatar = gateway_client.put(
        "/api/v1/player/avatar",
        files={"file": ("avatar.png", png_bytes, "image/png")},
        headers=user_a["headers"],
    )
    assert ok_avatar.status_code == 200
    get_avatar = gateway_client.get("/api/v1/player/avatar", headers=user_a["headers"])
    assert get_avatar.status_code == 200
    assert get_avatar.content == png_bytes

    # Team validation rejects wrong size, duplicates, and cards owned by another user.
    bad_size = gateway_client.post(
        "/api/v1/team/validate",
        json={"card_instance_ids": user_a["starter_ids"][:4]},
        headers=user_a["headers"],
    )
    assert bad_size.status_code == 200
    assert bad_size.json()["code"] == "INVALID_TEAM_SIZE"

    dup_team = gateway_client.put(
        "/api/v1/team",
        json={"card_instance_ids": [user_a["starter_ids"][0]] * 5},
        headers=user_a["headers"],
    )
    assert dup_team.status_code == 422

    stolen_team = gateway_client.put(
        "/api/v1/team",
        json={
            "card_instance_ids": [*user_a["starter_ids"][:4], user_b["starter_ids"][0]]
        },
        headers=user_a["headers"],
    )
    assert stolen_team.status_code == 403
    assert stolen_team.json()["error"]["code"] == "CARD_NOT_OWNED"


def test_full_duel_campaign_reward_stage_unlock_and_swap(
    gateway_client: httpx.Client,
) -> None:
    """Win stage_1 through Gateway, verify reward grant in cards_team, stage_2 unlock, and swap."""
    user = _setup_ready_player(gateway_client, faction="DX", prefix="camp")
    other_user = _setup_ready_player(gateway_client, faction="SX", prefix="other")

    # Stage 2 must be locked initially.
    locked = gateway_client.post(
        "/api/v1/duels",
        json={
            "encounter_id": "stage_2",
            "active_instance_ids": user["starter_ids"][:3],
            "reserve_instance_ids": user["starter_ids"][3:5],
        },
        headers=user["headers"],
    )
    assert locked.status_code == 403
    assert locked.json()["error"]["code"] == "ENCOUNTER_LOCKED"

    # Play stage_1 until we get a win (Lv.1 vs Lv.1 can rarely lose to charisma crits).
    final_state: dict[str, Any] | None = None
    won_duel_id: str | None = None
    for _ in range(8):
        start = gateway_client.post(
            "/api/v1/duels",
            json={
                "encounter_id": "stage_1",
                "active_instance_ids": user["starter_ids"][:3],
                "reserve_instance_ids": user["starter_ids"][3:5],
            },
            headers=user["headers"],
        )
        assert start.status_code == 201, start.text
        duel_data = start.json()
        finished = _play_duel_to_finish(
            gateway_client,
            headers=user["headers"],
            duel_id=duel_data["duel_id"],
            initial_state=duel_data,
        )
        if finished["outcome"] == "win":
            final_state = finished
            won_duel_id = duel_data["duel_id"]
            break

    assert final_state is not None and won_duel_id is not None
    reward = final_state["reward_card"]
    assert reward is not None
    assert reward["card_id"] != "gabibbo"
    assert final_state["unlocked_stage"] == 2

    # Reward must now be persisted in cards_team collection (5 starters + 1 reward).
    collection = gateway_client.get("/api/v1/collection", headers=user["headers"])
    assert collection.status_code == 200
    owned_ids = {card["instance_id"] for card in collection.json()["cards"]}
    assert len(owned_ids) == 6
    assert reward["instance_id"] in owned_ids

    # Swap a starter card with the newly earned reward card.
    swap = gateway_client.patch(
        "/api/v1/team/swap",
        json={
            "remove_instance_id": user["starter_ids"][0],
            "add_instance_id": reward["instance_id"],
        },
        headers=user["headers"],
    )
    assert swap.status_code == 200, swap.text
    assert reward["instance_id"] in {c["instance_id"] for c in swap.json()["cards"]}

    # Stage 2 is now unlocked and stage 1 remains repeatable.
    encounters = gateway_client.get("/api/v1/encounters", headers=user["headers"])
    assert encounters.status_code == 200
    enc_body = encounters.json()
    assert enc_body["highest_unlocked_stage"] == 2
    assert enc_body["encounters"][0]["unlocked"] is True
    assert enc_body["encounters"][1]["unlocked"] is True

    # History detail is visible to owner but forbidden to another user.
    detail = gateway_client.get(
        f"/api/v1/duels/history/{won_duel_id}", headers=user["headers"]
    )
    assert detail.status_code == 200
    assert detail.json()["outcome"] == "win"

    forbidden = gateway_client.get(
        f"/api/v1/duels/history/{won_duel_id}", headers=other_user["headers"]
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["error"]["code"] == "NOT_DUEL_OWNER"


def test_duel_swap_and_guaranteed_escape(gateway_client: httpx.Client) -> None:
    """Verify active duel lookup, SWAP_CARD, 100% ESCAPE without reward, and 409 after finish."""
    user = _setup_ready_player(gateway_client, faction="SX", prefix="esc")
    start = gateway_client.post(
        "/api/v1/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": user["starter_ids"][:3],
            "reserve_instance_ids": user["starter_ids"][3:5],
        },
        headers=user["headers"],
    )
    assert start.status_code == 201
    duel_id = start.json()["duel_id"]

    active = gateway_client.get("/api/v1/duels/active", headers=user["headers"])
    assert active.status_code == 200
    assert active.json()["duel_id"] == duel_id

    swap_act = gateway_client.post(
        f"/api/v1/duels/{duel_id}/action",
        json={
            "action": "SWAP_CARD",
            "out_instance_id": user["starter_ids"][1],
            "in_instance_id": user["starter_ids"][3],
        },
        headers=user["headers"],
    )
    assert swap_act.status_code == 200
    assert swap_act.json()["player_active"][1]["instance_id"] == user["starter_ids"][3]

    escape = gateway_client.post(
        f"/api/v1/duels/{duel_id}/action",
        json={"action": "ESCAPE"},
        headers=user["headers"],
    )
    assert escape.status_code == 200
    esc_body = escape.json()
    assert esc_body["fsm_state"] == "GameOver"
    assert esc_body["outcome"] == "escaped"
    assert esc_body["reward_card"] is None

    # No active duel remains, and further actions return 409.
    assert (
        gateway_client.get("/api/v1/duels/active", headers=user["headers"]).status_code
        == 404
    )
    after_finish = gateway_client.post(
        f"/api/v1/duels/{duel_id}/action",
        json={"action": "ESCAPE"},
        headers=user["headers"],
    )
    assert after_finish.status_code == 409
    assert after_finish.json()["error"]["code"] == "DUEL_ALREADY_FINISHED"
