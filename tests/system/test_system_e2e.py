"""Live system end-to-end tests verifying the full Docker Compose stack."""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import time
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
LOCUSTFILE_PATH = REPO_ROOT / "tests" / "system" / "locust" / "locustfile.py"

BACKEND_SERVICES: tuple[str, ...] = (
    "gateway",
    "registration",
    "login",
    "cards_team",
    "duels",
    "logger",
)
DATASTORE_SERVICES: tuple[str, ...] = (
    "registration-redis",
    "login-redis",
    "duels-redis",
    "logger-mongo",
)
ALL_COMPOSE_SERVICES: tuple[str, ...] = BACKEND_SERVICES + DATASTORE_SERVICES


def _compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run a docker compose command from the repository root."""
    return subprocess.run(
        ["docker", "compose", *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=check,
    )


def _list_compose_containers() -> dict[str, dict[str, Any]]:
    """Return a map of Compose service name -> container status dict."""
    proc = _compose("ps", "--format", "json")
    raw = proc.stdout.strip()
    if not raw:
        return {}

    # Compose v2 emits either NDJSON (one object per line) or a JSON array.
    records: list[dict[str, Any]]
    if raw.startswith("["):
        records = json.loads(raw)
    else:
        records = [json.loads(line) for line in raw.splitlines() if line.strip()]

    by_service: dict[str, dict[str, Any]] = {}
    for item in records:
        match item:
            case {"Service": str(service_name)}:
                by_service[service_name] = item
    return by_service


def _wait_service_healthy(service: str, *, timeout_s: float = 45.0) -> None:
    """Wait until a Compose service reports state=running and health=healthy."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        containers = _list_compose_containers()
        info = containers.get(service, {})
        if info.get("State") == "running" and info.get("Health") == "healthy":
            return
        time.sleep(1.0)
    raise AssertionError(
        f"Service '{service}' did not become healthy within {timeout_s}s."
    )


@pytest.fixture(scope="module")
def gateway_client() -> Iterator[httpx.Client]:
    """HTTPX client verifying TLS against the project root CA."""
    assert CA_CERT_PATH.is_file(), f"Missing CA cert at {CA_CERT_PATH}."
    ssl_ctx = ssl.create_default_context(cafile=str(CA_CERT_PATH))
    with httpx.Client(base_url=BASE_URL, verify=ssl_ctx, timeout=15.0) as client:
        yield client


def _create_ready_player(
    client: httpx.Client, *, prefix: str, password: str
) -> dict[str, Any]:
    """Register, log in, initialize faction/starters, and save a 5-card team."""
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
    access_token = tok.json()["access_token"]
    headers = {"Authorization": f"Bearer {access_token}"}

    init = client.post(
        "/api/v1/player/initialize",
        json={"faction": "DX"},
        headers=headers,
    )
    assert init.status_code == 201, init.text
    starter_ids = [card["instance_id"] for card in init.json()["starter_cards"]]

    team = client.put(
        "/api/v1/team",
        json={"card_instance_ids": starter_ids},
        headers=headers,
    )
    assert team.status_code == 200, team.text

    return {
        "username": username,
        "password": password,
        "user_id": user_id,
        "access_token": access_token,
        "headers": headers,
        "starter_ids": starter_ids,
    }


def test_all_compose_services_healthy_and_non_root() -> None:
    """All 10 Compose services are healthy, non-root, and only Gateway publishes host ports."""
    containers = _list_compose_containers()
    for svc in ALL_COMPOSE_SERVICES:
        assert svc in containers, f"Missing Compose service '{svc}'."
        assert containers[svc].get("State") == "running", f"{svc} is not running."
        assert containers[svc].get("Health") == "healthy", f"{svc} is not healthy."

        publishers = containers[svc].get("Publishers") or []
        published_host_ports = [
            p.get("PublishedPort") for p in publishers if p.get("PublishedPort")
        ]
        if svc == "gateway":
            assert 8443 in published_host_ports
        else:
            assert not published_host_ports, (
                f"Internal service '{svc}' should not publish host ports: {published_host_ports}"
            )

    # Every Python backend container must run as non-root appuser (UID 10001).
    for svc in BACKEND_SERVICES:
        uid_proc = _compose("exec", "-T", svc, "id", "-u")
        assert uid_proc.stdout.strip() == "10001", (
            f"Expected UID 10001 in {svc}, got {uid_proc.stdout.strip()!r}"
        )


def test_gateway_https_tls_enforced_and_plaintext_rejected(
    gateway_client: httpx.Client,
) -> None:
    """Gateway serves valid CA-signed HTTPS and rejects plaintext HTTP or untrusted TLS."""
    ok = gateway_client.get("/health")
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok", "service": "gateway"}

    # Plaintext HTTP against the TLS port must fail.
    plain_url = BASE_URL.replace("https://", "http://", 1)
    with (
        httpx.Client(base_url=plain_url, timeout=5.0) as plain_client,
        pytest.raises(httpx.HTTPError),
    ):
        plain_client.get("/health")

    # Default system trust store must reject the self-signed project CA.
    with (
        httpx.Client(base_url=BASE_URL, verify=True, timeout=5.0) as strict_client,
        pytest.raises(httpx.ConnectError),
    ):
        strict_client.get("/health")


def test_crash_safe_duel_recovery_across_restart_and_redis_flush(
    gateway_client: httpx.Client,
) -> None:
    """Active duel survives both a real duels container restart and a full Redis flush (US-25)."""
    player = _create_ready_player(
        gateway_client, prefix="crash", password="CrashTest!Pass2026"
    )

    start = gateway_client.post(
        "/api/v1/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": player["starter_ids"][:3],
            "reserve_instance_ids": player["starter_ids"][3:5],
        },
        headers=player["headers"],
    )
    assert start.status_code == 201, start.text
    duel_id = start.json()["duel_id"]

    # Advance the duel by one ATTACK so HP and turn state change.
    atk = gateway_client.post(
        f"/api/v1/duels/{duel_id}/action",
        json={
            "action": "ATTACK",
            "attacker_instance_id": player["starter_ids"][0],
            "target_slot": 0,
        },
        headers=player["headers"],
    )
    assert atk.status_code == 200, atk.text
    before_crash = atk.json()
    expected_turn = before_crash["turn"]
    expected_state = before_crash["fsm_state"]
    expected_player_hp = [c["hp"] for c in before_crash["player_active"]]
    expected_enemy_hp = [c["hp"] for c in before_crash["enemy_active"]]

    # 1) Restart the duels container and verify recovery from duels-redis AOF / SQLite.
    _compose("restart", "duels")
    _wait_service_healthy("duels", timeout_s=45.0)

    after_restart = gateway_client.get(
        "/api/v1/duels/active", headers=player["headers"]
    )
    assert after_restart.status_code == 200, after_restart.text
    restarted_body = after_restart.json()
    assert restarted_body["duel_id"] == duel_id
    assert restarted_body["turn"] == expected_turn
    assert restarted_body["fsm_state"] == expected_state
    assert [c["hp"] for c in restarted_body["player_active"]] == expected_player_hp
    assert [c["hp"] for c in restarted_body["enemy_active"]] == expected_enemy_hp

    # 2) Wipe duels-redis completely and verify transparent recovery from encrypted SQLite checkpoint.
    flush = _compose("exec", "-T", "duels-redis", "redis-cli", "FLUSHALL")
    assert "OK" in flush.stdout

    after_flush = gateway_client.get("/api/v1/duels/active", headers=player["headers"])
    assert after_flush.status_code == 200, after_flush.text
    flushed_body = after_flush.json()
    assert flushed_body["duel_id"] == duel_id
    assert flushed_body["turn"] == expected_turn
    assert flushed_body["fsm_state"] == expected_state
    assert [c["hp"] for c in flushed_body["player_active"]] == expected_player_hp
    assert [c["hp"] for c in flushed_body["enemy_active"]] == expected_enemy_hp

    # Cleanly close the duel using guaranteed ESCAPE.
    esc = gateway_client.post(
        f"/api/v1/duels/{duel_id}/action",
        json={"action": "ESCAPE"},
        headers=player["headers"],
    )
    assert esc.status_code == 200
    assert esc.json()["outcome"] == "escaped"


def test_logger_pull_ingests_audit_events_into_mongo_without_leaking_secrets(
    gateway_client: httpx.Client,
) -> None:
    """Logger pulls events from all 5 services into MongoDB without exposing secrets."""
    secret_password = f"UltraSecret!{uuid.uuid4().hex[:8]}"
    player = _create_ready_player(
        gateway_client, prefix="audit", password=secret_password
    )

    # Trigger events on cards_team and duels as well.
    prof = gateway_client.get("/api/v1/player/profile", headers=player["headers"])
    assert prof.status_code == 200

    start = gateway_client.post(
        "/api/v1/duels",
        json={
            "encounter_id": "stage_1",
            "active_instance_ids": player["starter_ids"][:3],
            "reserve_instance_ids": player["starter_ids"][3:5],
        },
        headers=player["headers"],
    )
    assert start.status_code == 201
    duel_id = start.json()["duel_id"]
    esc = gateway_client.post(
        f"/api/v1/duels/{duel_id}/action",
        json={"action": "ESCAPE"},
        headers=player["headers"],
    )
    assert esc.status_code == 200

    # Query logger internally from inside the logger container (since logger is not exposed publicly).
    probe_script = """
import json, os, ssl, sys, httpx

ca = ssl.create_default_context(cafile=os.environ["CA_CERT_PATH"])
tok = os.environ["INTERNAL_SERVICE_TOKEN"]
jwt_tok = sys.argv[1]
client = httpx.Client(base_url="https://localhost:8005", verify=ca, timeout=10.0)

poll = client.post("/logs/poll-now", headers={"X-Internal-Service-Token": tok})
assert poll.status_code == 200, poll.text

by_svc = {}
for svc in ("gateway", "registration", "login", "cards_team", "duels"):
    res = client.get(f"/logs?service={svc}&limit=20", headers={"X-Internal-Service-Token": tok})
    assert res.status_code == 200, res.text
    by_svc[svc] = res.json()["logs"]

user_logs = client.get("/logs?limit=50", headers={"Authorization": f"Bearer {jwt_tok}"})
assert user_logs.status_code == 200, user_logs.text

print(json.dumps({"poll": poll.json(), "by_svc": by_svc, "user": user_logs.json(), "internal_token": tok}))
"""
    proc = _compose(
        "exec", "-T", "logger", "python", "-c", probe_script, player["access_token"]
    )
    result = json.loads(proc.stdout)

    assert result["poll"]["polled_services"] == 5
    by_svc: dict[str, list[dict[str, Any]]] = result["by_svc"]
    for svc_name in ("gateway", "registration", "login", "cards_team", "duels"):
        assert len(by_svc[svc_name]) > 0, (
            f"Expected ingested MongoDB audit logs for service '{svc_name}'."
        )

    # JWT-scoped query returns only events owned by this user.
    user_logs = result["user"]["logs"]
    assert len(user_logs) > 0
    assert all(entry["user_id"] == player["user_id"] for entry in user_logs)

    # Ensure sensitive secrets never leak into MongoDB audit records.
    serialized_logs = json.dumps(by_svc) + json.dumps(user_logs)
    assert secret_password not in serialized_logs
    assert player["access_token"] not in serialized_logs
    assert result["internal_token"] not in serialized_logs


def test_locust_headless_smoke_against_gateway() -> None:
    """Short headless Locust run against Gateway completes with zero request failures."""
    assert LOCUSTFILE_PATH.is_file()
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "locust",
            "-f",
            str(LOCUSTFILE_PATH),
            "--host",
            BASE_URL,
            "--headless",
            "-u",
            "2",
            "-r",
            "2",
            "-t",
            "6s",
            "--only-summary",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Locust failed:\n{proc.stdout}\n{proc.stderr}"
