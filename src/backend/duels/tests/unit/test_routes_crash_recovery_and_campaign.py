"""Route, campaign progression, crash recovery (US-25), encryption, and history tests."""

from __future__ import annotations

import sqlite3
import uuid

from fastapi.testclient import TestClient


def _auth(jwt_helper, user_id: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {jwt_helper.valid(sub=user_id)}"}


def test_health_and_encounters_catalogue(client: TestClient, jwt_helper) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["service"] == "duels"
    assert body["stages_count"] == 8
    assert body["db_connected"] is True
    assert body["redis_connected"] is True

    assert client.post("/health").status_code == 405
    assert client.get("/encounters").status_code == 401

    user_id = str(uuid.uuid4())
    enc = client.get("/encounters", headers=_auth(jwt_helper, user_id))
    assert enc.status_code == 200
    enc_body = enc.json()
    assert enc_body["highest_unlocked_stage"] == 1
    assert len(enc_body["encounters"]) == 8
    assert enc_body["encounters"][0]["unlocked"] is True
    assert enc_body["encounters"][1]["unlocked"] is False
    assert all(e["escape_probability"] == 1.0 for e in enc_body["encounters"])

    boss = enc_body["encounters"][7]
    assert boss["encounter_id"] == "stage_8"
    assert boss["is_boss"] is True
    assert boss["enemy_team"][0]["card_id"] == "gabibbo"
    assert len(boss["enemy_team"]) == 5


def test_crash_recovery_from_sqlite_checkpoint_and_at_rest_encryption(
    client: TestClient,
    jwt_helper,
    fake_cards_client,
    redis_store,
    duels_settings,
) -> None:
    user_id = str(uuid.uuid4())
    headers = _auth(jwt_helper, user_id)
    team_ids = fake_cards_client.register_team(user_id, faction="DX")

    # Locked stage -> 403 ENCOUNTER_LOCKED.
    locked = client.post(
        "/duels",
        json={
            "encounter_id": "stage_2",
            "active_instance_ids": team_ids[:3],
            "reserve_instance_ids": team_ids[3:5],
        },
        headers=headers,
    )
    assert locked.status_code == 403
    assert locked.json()["error"]["code"] == "ENCOUNTER_LOCKED"

    # Unknown encounter -> 404.
    unknown = client.post(
        "/duels",
        json={
            "encounter_id": "stage_99",
            "active_instance_ids": team_ids[:3],
            "reserve_instance_ids": team_ids[3:5],
        },
        headers=headers,
    )
    assert unknown.status_code == 404

    # Invalid deployment (foreign card) -> 422.
    bad_deploy = client.post(
        "/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": [*team_ids[:2], str(uuid.uuid4())],
            "reserve_instance_ids": team_ids[3:5],
        },
        headers=headers,
    )
    assert bad_deploy.status_code == 422

    # Start stage_1 -> 201 Created.
    start = client.post(
        "/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": team_ids[:3],
            "reserve_instance_ids": team_ids[3:5],
        },
        headers=headers,
    )
    assert start.status_code == 201
    duel = start.json()
    duel_id = duel["duel_id"]

    # Starting a second active duel -> 409 ACTIVE_DUEL_EXISTS.
    dup = client.post(
        "/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": team_ids[:3],
            "reserve_instance_ids": team_ids[3:5],
        },
        headers=headers,
    )
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "ACTIVE_DUEL_EXISTS"

    # Perform 1 attack to advance turn state.
    atk = client.post(
        f"/duels/{duel_id}/action",
        json={
            "action": "ATTACK",
            "attacker_instance_id": duel["player_active"][0]["instance_id"],
            "target_slot": 0,
        },
        headers=headers,
    )
    assert atk.status_code == 200
    after_turn_1 = atk.json()
    assert after_turn_1["turn"] == 2

    # Verify Redis payload is encrypted (no plaintext card_id or encounter_id).
    redis_raw = redis_store.data[f"duel:{duel_id}"]
    assert "hitler" not in redis_raw
    assert "stage_1" not in redis_raw

    # Verify SQLite checkpoint on disk is encrypted at rest.
    raw_db_bytes = duels_settings.sqlite_path.read_bytes()
    assert b"stage_1" not in raw_db_bytes
    assert b"hitler" not in raw_db_bytes

    with sqlite3.connect(duels_settings.sqlite_path) as conn:
        row = conn.execute(
            "SELECT nonce, ciphertext FROM active_duels_checkpoint WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        assert row is not None
        assert len(row[0]) == 12

    # SIMULATE REDIS CRASH / DATA LOSS (US-25): flush Redis completely!
    redis_store.flush()
    assert f"active_duel:{user_id}" not in redis_store.data

    # GET /duels/active transparently recovers exact FSM state from SQLite checkpoint and repopulates Redis!
    resumed = client.get("/duels/active", headers=headers)
    assert resumed.status_code == 200
    assert resumed.json()["duel_id"] == duel_id
    assert resumed.json()["turn"] == 2
    assert resumed.json()["fsm_state"] == after_turn_1["fsm_state"]
    assert f"active_duel:{user_id}" in redis_store.data


def test_full_win_unlock_repeatability_escape_ownership_and_logs(
    client: TestClient,
    jwt_helper,
    fake_cards_client,
    internal_token: str,
) -> None:
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    headers_a = _auth(jwt_helper, user_a)
    headers_b = _auth(jwt_helper, user_b)
    team_a = fake_cards_client.register_team(
        user_a,
        faction="DX",
        card_ids=["hitler", "mussolini", "stalin", "mao_zedong", "castro"],
    )

    # Start stage_1 and win by attacking alive enemies with Lv.3 cards.
    duel = client.post(
        "/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": team_a[:3],
            "reserve_instance_ids": team_a[3:5],
        },
        headers=headers_a,
    ).json()
    duel_id = duel["duel_id"]

    # Another user cannot read or act in user_a's duel -> 403 NOT_DUEL_OWNER.
    assert client.get(f"/duels/{duel_id}", headers=headers_b).status_code == 403
    assert (
        client.post(
            f"/duels/{duel_id}/action",
            json={"action": "ESCAPE"},
            headers=headers_b,
        ).status_code
        == 403
    )

    while duel["fsm_state"] != "GameOver":
        attacker = next(c for c in duel["player_active"] if c["alive"])
        target = next(c for c in duel["enemy_active"] if c["alive"])
        res = client.post(
            f"/duels/{duel_id}/action",
            json={
                "action": "ATTACK",
                "attacker_instance_id": attacker["instance_id"],
                "target_slot": target["slot"],
            },
            headers=headers_a,
        )
        assert res.status_code == 200
        duel = res.json()

    assert duel["outcome"] == "win"
    assert duel["unlocked_stage"] == 2
    assert duel["reward_card"] is not None
    assert duel["reward_card"]["card_id"] != "gabibbo"

    # Active duel is cleared after GameOver.
    assert client.get("/duels/active", headers=headers_a).status_code == 404

    # GET /duels/{duel_id} still serves final outcome snapshot (US-20).
    final_get = client.get(f"/duels/{duel_id}", headers=headers_a)
    assert final_get.status_code == 200
    assert final_get.json()["outcome"] == "win"

    # Encounters list now shows stage_2 unlocked and stage_1 completed.
    enc = client.get("/encounters", headers=headers_a).json()
    assert enc["highest_unlocked_stage"] == 2
    assert enc["encounters"][0]["completed"] is True
    assert enc["encounters"][1]["unlocked"] is True

    # Repeat stage_1 (US-12) and test guaranteed ESCAPE (US-21).
    repeat = client.post(
        "/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": team_a[:3],
            "reserve_instance_ids": team_a[3:5],
        },
        headers=headers_a,
    )
    assert repeat.status_code == 201
    esc_duel_id = repeat.json()["duel_id"]

    esc = client.post(
        f"/duels/{esc_duel_id}/action",
        json={"action": "ESCAPE"},
        headers=headers_a,
    )
    assert esc.status_code == 200
    assert esc.json()["outcome"] == "escaped"
    assert esc.json()["reward_card"] is None
    assert esc.json()["unlocked_stage"] is None

    # History endpoints (US-23, US-24), limit parameter, and ownership isolation.
    hist = client.get("/duels/history", headers=headers_a)
    assert hist.status_code == 200
    assert hist.json()["count"] == 2

    hist_limited = client.get("/duels/history?limit=1", headers=headers_a)
    assert hist_limited.status_code == 200
    assert hist_limited.json()["count"] == 1
    assert len(hist_limited.json()["history"]) == 1

    assert client.get("/duels/history?limit=0", headers=headers_a).status_code == 422
    assert client.get("/duels/history?limit=201", headers=headers_a).status_code == 422

    detail = client.get(f"/duels/history/{duel_id}", headers=headers_a)
    assert detail.status_code == 200
    assert detail.json()["total_damage_dealt"] > 0
    assert len(detail.json()["combat_log"]) >= 5

    assert client.get(f"/duels/history/{duel_id}", headers=headers_b).status_code == 403

    # Internal logs pull endpoint.
    assert client.get("/internal/logs").status_code == 403
    logs = client.get(
        "/internal/logs",
        headers={"X-Internal-Service-Token": internal_token},
    )
    assert logs.status_code == 200
    ev_types = {ev["event_type"] for ev in logs.json()["events"]}
    assert {"DUEL_STARTED", "DUEL_FINISHED", "STAGE_UNLOCKED", "DUEL_ESCAPED"}.issubset(
        ev_types
    )
