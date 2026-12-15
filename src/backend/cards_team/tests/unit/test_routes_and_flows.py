"""End-to-end FastAPI route tests for all Cards & Team endpoints."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

PNG_SAMPLE = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x01" * 24
JPEG_SAMPLE = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\x02" * 24


def _auth_headers(jwt_helper, user_id: str, username: str = "enrico") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {jwt_helper.valid(sub=user_id, username=username)}"
    }


def test_health_and_security_headers(client: TestClient) -> None:
    res = client.get("/health", headers={"X-Request-ID": "req-health-1"})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["service"] == "cards_team"
    assert body["catalog_cards_count"] == 21
    assert body["collectible_cards_count"] == 20
    assert body["db_connected"] is True

    assert res.headers["X-Request-ID"] == "req-health-1"
    assert res.headers["X-Content-Type-Options"] == "nosniff"
    assert res.headers["X-Frame-Options"] == "DENY"
    assert "Strict-Transport-Security" in res.headers

    bad_method = client.post("/health")
    assert bad_method.status_code == 405
    assert bad_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_catalog_endpoints_and_images(client: TestClient) -> None:
    all_res = client.get("/cards")
    assert all_res.status_code == 200
    assert all_res.json()["count"] == 21

    filtered = client.get("/cards", params={"level": 1, "faction": "DX"})
    assert filtered.status_code == 200
    assert filtered.json()["count"] == 5
    assert all(
        c["level"] == 1 and c["faction"] == "DX" for c in filtered.json()["cards"]
    )

    boss_filter = client.get("/cards", params={"level": 4})
    assert boss_filter.status_code == 200
    assert boss_filter.json()["count"] == 1
    assert boss_filter.json()["cards"][0]["card_id"] == "gabibbo"
    assert boss_filter.json()["cards"][0]["obtainable"] is False

    invalid_filter = client.get("/cards", params={"level": 9})
    assert invalid_filter.status_code == 422
    assert invalid_filter.json()["error"]["code"] == "VALIDATION_ERROR"

    card_res = client.get("/cards/hitler")
    assert card_res.status_code == 200
    assert card_res.json()["passive_skill"]["code"] == "PROPAGANDA_RADIOFONICA"

    missing_card = client.get("/cards/does_not_exist")
    assert missing_card.status_code == 404
    assert missing_card.json()["error"]["code"] == "CARD_NOT_FOUND"

    img_res = client.get("/cards/pinochet/image")
    assert img_res.status_code == 200
    assert img_res.headers["content-type"].startswith("image/jpeg")
    assert img_res.content.startswith(b"\xff\xd8\xff")

    boss_img = client.get("/cards/gabibbo/image")
    assert boss_img.status_code == 200
    assert boss_img.headers["content-type"].startswith("image/jpeg")

    missing_img = client.get("/cards/nope/image")
    assert missing_img.status_code == 404
    assert missing_img.json()["error"]["code"] == "CARD_IMAGE_NOT_FOUND"


def test_onboarding_profile_and_collection_isolation(
    client: TestClient,
    jwt_helper,
) -> None:
    assert client.get("/player/profile").status_code == 401
    assert client.get("/collection").status_code == 401

    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    headers_a = _auth_headers(jwt_helper, user_a, "player_a")
    headers_b = _auth_headers(jwt_helper, user_b, "player_b")

    pre_profile = client.get("/player/profile", headers=headers_a)
    assert pre_profile.status_code == 200
    assert pre_profile.json()["initialized"] is False
    assert pre_profile.json()["collection_count"] == 0

    bad_faction = client.post(
        "/player/initialize", json={"faction": "CENTER"}, headers=headers_a
    )
    assert bad_faction.status_code == 422

    extra_field = client.post(
        "/player/initialize",
        json={"faction": "DX", "user_id": "spoofed"},
        headers=headers_a,
    )
    assert extra_field.status_code == 422

    init_a = client.post(
        "/player/initialize", json={"faction": "DX"}, headers=headers_a
    )
    assert init_a.status_code == 201
    init_body = init_a.json()
    assert init_body["user_id"] == user_a
    assert init_body["faction"] == "DX"
    assert len(init_body["starter_cards"]) == 5
    starter_card_ids = [c["card_id"] for c in init_body["starter_cards"]]
    assert len(set(starter_card_ids)) == 5
    assert all(
        c["level"] == 1 and c["obtainable"] is True for c in init_body["starter_cards"]
    )
    assert "gabibbo" not in starter_card_ids

    # Re-initializing returns 409 Conflict.
    dup_init = client.post(
        "/player/initialize", json={"faction": "SX"}, headers=headers_a
    )
    assert dup_init.status_code == 409
    assert dup_init.json()["error"]["code"] == "ALREADY_INITIALIZED"

    # Profile reflects initialized state and collection isolation holds for user_b.
    prof_a = client.get("/player/profile", headers=headers_a)
    assert prof_a.status_code == 200
    assert prof_a.json()["initialized"] is True
    assert prof_a.json()["collection_count"] == 5

    coll_b = client.get("/collection", headers=headers_b)
    assert coll_b.status_code == 200
    assert coll_b.json()["count"] == 0


def test_avatar_upload_validation_and_download(
    client: TestClient,
    jwt_helper,
    cards_team_settings,
) -> None:
    user_id = str(uuid.uuid4())
    headers = _auth_headers(jwt_helper, user_id)

    assert client.get("/player/avatar", headers=headers).status_code == 404

    # Invalid magic bytes rejected with 400.
    bad_magic = client.put(
        "/player/avatar",
        headers=headers,
        files={"file": ("evil.png", b"not-a-real-png", "image/png")},
    )
    assert bad_magic.status_code == 400
    assert bad_magic.json()["error"]["code"] == "INVALID_AVATAR_IMAGE"

    # Oversized payload (> 2 MiB) rejected with 413.
    oversized = PNG_SAMPLE + (b"\x00" * (cards_team_settings.avatar_max_bytes + 1))
    too_big = client.put(
        "/player/avatar",
        headers=headers,
        files={"file": ("huge.png", oversized, "image/png")},
    )
    assert too_big.status_code == 413
    assert too_big.json()["error"]["code"] == "AVATAR_TOO_LARGE"

    # Valid PNG accepted and downloadable.
    up_png = client.put(
        "/player/avatar",
        headers=headers,
        files={"file": ("../../etc/passwd.png", PNG_SAMPLE, "image/png")},
    )
    assert up_png.status_code == 200
    assert up_png.json()["content_type"] == "image/png"
    assert up_png.json()["size_bytes"] == len(PNG_SAMPLE)

    dl_png = client.get("/player/avatar", headers=headers)
    assert dl_png.status_code == 200
    assert dl_png.headers["content-type"].startswith("image/png")
    assert dl_png.content == PNG_SAMPLE

    # Replacing with valid JPEG removes previous file and serves JPEG.
    files_before = list(cards_team_settings.avatars_dir.iterdir())
    assert len(files_before) == 1

    up_jpg = client.put(
        "/player/avatar",
        headers=headers,
        files={"file": ("photo.jpg", JPEG_SAMPLE, "image/jpeg")},
    )
    assert up_jpg.status_code == 200
    assert up_jpg.json()["content_type"] == "image/jpeg"

    files_after = list(cards_team_settings.avatars_dir.iterdir())
    assert len(files_after) == 1
    assert files_after[0].suffix == ".jpg"

    dl_jpg = client.get("/player/avatar", headers=headers)
    assert dl_jpg.status_code == 200
    assert dl_jpg.headers["content-type"].startswith("image/jpeg")
    assert dl_jpg.content == JPEG_SAMPLE


def test_team_management_rewards_battle_context_and_internal_logs(
    client: TestClient,
    jwt_helper,
    internal_token: str,
) -> None:
    user_a = str(uuid.uuid4())
    user_b = str(uuid.uuid4())
    headers_a = _auth_headers(jwt_helper, user_a, "enrico")
    headers_b = _auth_headers(jwt_helper, user_b, "rival")
    internal_headers = {"X-Internal-Service-Token": internal_token}

    # Internal endpoints reject missing/wrong token.
    assert client.get(f"/internal/players/{user_a}/battle-context").status_code == 403
    assert (
        client.get(
            f"/internal/players/{user_a}/battle-context",
            headers={"X-Internal-Service-Token": "wrong"},
        ).status_code
        == 403
    )

    # Battle context fails before initialization.
    pre_ctx = client.get(
        f"/internal/players/{user_a}/battle-context",
        headers=internal_headers,
    )
    assert pre_ctx.status_code == 422
    assert pre_ctx.json()["error"]["code"] == "PLAYER_NOT_INITIALIZED"

    # Initialize both users.
    init_a = client.post(
        "/player/initialize", json={"faction": "SX"}, headers=headers_a
    ).json()
    init_b = client.post(
        "/player/initialize", json={"faction": "DX"}, headers=headers_b
    ).json()
    cards_a = [c["instance_id"] for c in init_a["starter_cards"]]
    cards_b = [c["instance_id"] for c in init_b["starter_cards"]]

    # Validate team endpoint returns explicit reasons.
    val_short = client.post(
        "/team/validate",
        json={"card_instance_ids": cards_a[:4]},
        headers=headers_a,
    )
    assert val_short.status_code == 200
    assert val_short.json()["valid"] is False
    assert val_short.json()["code"] == "INVALID_TEAM_SIZE"

    val_foreign = client.post(
        "/team/validate",
        json={"card_instance_ids": [*cards_a[:4], cards_b[0]]},
        headers=headers_a,
    )
    assert val_foreign.status_code == 200
    assert val_foreign.json()["valid"] is False
    assert val_foreign.json()["code"] == "CARD_NOT_OWNED"

    # PUT /team error branches.
    assert (
        client.put(
            "/team", json={"card_instance_ids": cards_a[:4]}, headers=headers_a
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/team",
            json={
                "card_instance_ids": [
                    cards_a[0],
                    cards_a[0],
                    cards_a[1],
                    cards_a[2],
                    cards_a[3],
                ]
            },
            headers=headers_a,
        ).status_code
        == 422
    )
    assert (
        client.put(
            "/team",
            json={"card_instance_ids": [*cards_a[:4], cards_b[0]]},
            headers=headers_a,
        ).status_code
        == 403
    )

    # Save valid 5-card team.
    put_ok = client.put("/team", json={"card_instance_ids": cards_a}, headers=headers_a)
    assert put_ok.status_code == 200
    assert put_ok.json()["valid"] is True
    assert put_ok.json()["card_instance_ids"] == cards_a

    # Battle context now succeeds for duels.
    ctx = client.get(
        f"/internal/players/{user_a}/battle-context", headers=internal_headers
    )
    assert ctx.status_code == 200
    ctx_body = ctx.json()
    assert ctx_body["faction"] == "SX"
    assert ctx_body["team_valid"] is True
    assert len(ctx_body["team"]) == 5

    # Reward endpoint rejects Boss gabibbo as reward drop.
    boss_drop = client.post(
        f"/internal/players/{user_a}/rewards",
        json={
            "duel_id": str(uuid.uuid4()),
            "outcome": "win",
            "reward_card_id": "gabibbo",
        },
        headers=internal_headers,
    )
    assert boss_drop.status_code == 422
    assert boss_drop.json()["error"]["code"] == "INVALID_REWARD_CARD"

    # Reward endpoint rejects reward_card_id on escaped/loss.
    bad_escape = client.post(
        f"/internal/players/{user_a}/rewards",
        json={
            "duel_id": str(uuid.uuid4()),
            "outcome": "escaped",
            "reward_card_id": "castro",
        },
        headers=internal_headers,
    )
    assert bad_escape.status_code == 422
    assert bad_escape.json()["error"]["code"] == "REWARD_NOT_ALLOWED_FOR_OUTCOME"

    # Win grants reward card + increments wins, idempotent on duel_id.
    duel_win_id = str(uuid.uuid4())
    reward_res = client.post(
        f"/internal/players/{user_a}/rewards",
        json={"duel_id": duel_win_id, "outcome": "win", "reward_card_id": "castro"},
        headers=internal_headers,
    )
    assert reward_res.status_code == 200
    reward_body = reward_res.json()
    assert reward_body["already_processed"] is False
    assert reward_body["stats"] == {
        "total_encounters": 1,
        "wins": 1,
        "losses": 0,
        "escapes": 0,
    }
    assert reward_body["reward_card"]["card_id"] == "castro"
    assert reward_body["reward_card"]["obtained_via"] == f"reward:{duel_win_id}"
    reward_instance_id = reward_body["reward_card"]["instance_id"]

    # Retry same duel_id is idempotent.
    retry_res = client.post(
        f"/internal/players/{user_a}/rewards",
        json={"duel_id": duel_win_id, "outcome": "win", "reward_card_id": "castro"},
        headers=internal_headers,
    )
    assert retry_res.status_code == 200
    assert retry_res.json()["already_processed"] is True
    assert retry_res.json()["stats"]["wins"] == 1

    # Loss and escaped outcomes update stats without granting cards.
    loss_res = client.post(
        f"/internal/players/{user_a}/rewards",
        json={"duel_id": str(uuid.uuid4()), "outcome": "loss", "reward_card_id": None},
        headers=internal_headers,
    )
    assert loss_res.status_code == 200
    assert loss_res.json()["stats"] == {
        "total_encounters": 2,
        "wins": 1,
        "losses": 1,
        "escapes": 0,
    }

    esc_res = client.post(
        f"/internal/players/{user_a}/rewards",
        json={
            "duel_id": str(uuid.uuid4()),
            "outcome": "escaped",
            "reward_card_id": None,
        },
        headers=internal_headers,
    )
    assert esc_res.status_code == 200
    assert esc_res.json()["stats"] == {
        "total_encounters": 3,
        "wins": 1,
        "losses": 1,
        "escapes": 1,
    }

    # Swap 1 card in team using the newly rewarded Castro card.
    swap_foreign = client.patch(
        "/team/swap",
        json={"remove_instance_id": cards_a[2], "add_instance_id": cards_b[0]},
        headers=headers_a,
    )
    assert swap_foreign.status_code == 403

    swap_same = client.patch(
        "/team/swap",
        json={"remove_instance_id": cards_a[2], "add_instance_id": cards_a[2]},
        headers=headers_a,
    )
    assert swap_same.status_code == 422

    swap_ok = client.patch(
        "/team/swap",
        json={"remove_instance_id": cards_a[2], "add_instance_id": reward_instance_id},
        headers=headers_a,
    )
    assert swap_ok.status_code == 200
    assert swap_ok.json()["card_instance_ids"][2] == reward_instance_id
    assert swap_ok.json()["cards"][2]["card_id"] == "castro"

    # Internal logs endpoint exposes buffered audit events for logger pull.
    assert client.get("/internal/logs").status_code == 403
    logs_res = client.get(
        "/internal/logs", params={"since_id": 0, "limit": 50}, headers=internal_headers
    )
    assert logs_res.status_code == 200
    logs_body = logs_res.json()
    assert logs_body["next_cursor"] >= 1
    event_types = {ev["event_type"] for ev in logs_body["events"]}
    assert {
        "PLAYER_INITIALIZED",
        "TEAM_REJECTED",
        "TEAM_UPDATED",
        "REWARD_GRANTED",
    }.issubset(event_types)
