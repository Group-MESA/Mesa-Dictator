"""Realistic Locust performance test targeting ONLY the public API Gateway.

Usage (local):
    uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443

Usage (Docker Web UI at http://localhost:8089):
    make locust

Notes:
    - Uses FastHttpUser (geventhttpclient) for low client-side CPU overhead under
      high concurrency while verifying TLS against secrets/ca.crt (or CA_CERT_PATH).
    - Simulates realistic player sessions: each virtual player registers and logs in
      once on startup (raising StopUser on unrecoverable auth failure instead of
      looping unauthenticated), browses the catalog/images, checks profile/team,
      inspects the campaign map, and plays multi-turn duels with human think-time.
    - The API Gateway enforces per-IP rate limiting on POST /api/v1/auth/register and
      POST /api/v1/auth/token (default: 200 req / 60s). For very high spawn rates from
      a single host IP, raise AUTH_RATE_LIMIT_REQUESTS on the gateway container.
"""

from __future__ import annotations

import math
import os
import random
import ssl
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import gevent
import gevent.ssl
from locust import FastHttpUser, between, task
from locust.contrib.fasthttp import insecure_ssl_context_factory
from locust.exception import StopUser

_MAX_RATE_LIMIT_RETRIES = 2
_MAX_RETRY_WAIT_SECONDS = 5.0
_MAX_DUEL_TURNS_PER_SESSION = 3
_RNG = random.Random()  # nosec B311 - non-cryptographic load-test pacing jitter


def _resolve_ca_cert_path() -> str | None:
    """Resolve the project root CA bundle path, or return None if unavailable."""
    env_ca = os.environ.get("CA_CERT_PATH", "").strip()
    if env_ca:
        candidate = Path(env_ca)
        if candidate.is_file():
            return str(candidate)

    # Works identically from both tests/system/locust/ (depth 3) and docs/locust/ (depth 2).
    for ancestor in (*Path(__file__).resolve().parents, Path.cwd()):
        candidate = ancestor / "secrets" / "ca.crt"
        if candidate.is_file():
            return str(candidate)

    return None


def _build_ssl_context() -> ssl.SSLContext:
    """Build a gevent SSLContext verified against the project CA when available."""
    ca_path = _resolve_ca_cert_path()
    if ca_path is not None:
        return gevent.ssl.create_default_context(cafile=ca_path)
    return insecure_ssl_context_factory()


def _safe_json(response: Any) -> Any:
    """Parse a JSON response body safely without raising on non-JSON payloads."""
    try:
        return response.json()
    except (ValueError, TypeError):
        return None


def _parse_retry_after(response: Any) -> float:
    """Extract a bounded Retry-After wait duration in seconds from a 429 response."""
    raw_value = response.headers.get("Retry-After", "1")
    try:
        parsed = float(raw_value)
    except (TypeError, ValueError):
        return 1.0
    if not math.isfinite(parsed):
        return 1.0
    return max(0.5, min(parsed, _MAX_RETRY_WAIT_SECONDS))


def _think(min_seconds: float = 0.5, max_seconds: float = 1.5) -> None:
    """Cooperative think-time pause simulating human reaction speed."""
    gevent.sleep(_RNG.uniform(min_seconds, max_seconds))


class MonsterTamersPlayer(FastHttpUser):
    """Simulated Monster Tamers player interacting exclusively with the API Gateway."""

    host = os.environ.get("GATEWAY_BASE_URL", "https://localhost:8443")
    wait_time = between(2.0, 5.0)
    insecure = _resolve_ca_cert_path() is None
    ssl_context_factory = staticmethod(_build_ssl_context)

    def _post_auth_with_backoff(self, path: str, **kwargs: Any) -> Any:
        """Send an auth POST request with bounded retry on Gateway 429 rate-limit."""
        response = None
        for attempt in range(_MAX_RATE_LIMIT_RETRIES + 1):
            response = self.client.post(path, name=path, **kwargs)
            if response.status_code != 429 or attempt >= _MAX_RATE_LIMIT_RETRIES:
                return response
            gevent.sleep(_parse_retry_after(response))
        return response

    def on_start(self) -> None:
        """Register, log in, choose faction, claim starter cards, and save a 5-card team."""
        suffix = uuid.uuid4().hex[:10]
        self.username = f"perf_{suffix}"
        self.password = "PerfTest!2026"
        self.faction = _RNG.choice(("DX", "SX"))
        self.headers: dict[str, str] = {}
        self.team_ids: list[str] = []
        self.sample_card_id: str = "pinochet"

        reg_res = self._post_auth_with_backoff(
            "/api/v1/auth/register",
            json={
                "username": self.username,
                "password": self.password,
                "email": f"{self.username}@example.com",
            },
        )
        if reg_res is None or reg_res.status_code not in (200, 201):
            raise StopUser()

        form_body = urlencode(
            {
                "grant_type": "password",
                "username": self.username,
                "password": self.password,
            }
        )
        tok_res = self._post_auth_with_backoff(
            "/api/v1/auth/token",
            data=form_body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if tok_res is None or tok_res.status_code != 200:
            raise StopUser()

        match _safe_json(tok_res):
            case {"access_token": str(token)} if token.strip():
                self.headers = {"Authorization": f"Bearer {token.strip()}"}
            case _:
                raise StopUser()

        init_res = self.client.post(
            "/api/v1/player/initialize",
            json={"faction": self.faction},
            headers=self.headers,
            name="/api/v1/player/initialize",
        )
        if init_res.status_code not in (200, 201):
            raise StopUser()

        match _safe_json(init_res):
            case {"starter_cards": list(starters)}:
                ids = [
                    card["instance_id"].strip()
                    for card in starters[:5]
                    if isinstance(card, dict)
                    and isinstance(card.get("instance_id"), str)
                    and card["instance_id"].strip()
                ]
            case _:
                ids = []

        if len(ids) != 5:
            raise StopUser()

        team_res = self.client.put(
            "/api/v1/team",
            json={"card_instance_ids": ids},
            headers=self.headers,
            name="/api/v1/team",
        )
        if team_res.status_code == 200:
            self.team_ids = ids
        else:
            raise StopUser()

    def on_stop(self) -> None:
        """Revoke the active JWT session cleanly on shutdown (US-05)."""
        if self.headers:
            self.client.post(
                "/api/v1/auth/logout",
                headers=self.headers,
                name="/api/v1/auth/logout",
            )
            self.headers = {}

    @task(3)
    def browse_catalog(self) -> None:
        """Browse the card catalog, open a card detail modal, and load its image (US-10, US-11)."""
        res = self.client.get("/api/v1/cards", name="/api/v1/cards")
        if res.status_code == 200:
            match _safe_json(res):
                case {"cards": list(cards)} if cards:
                    chosen = _RNG.choice(cards)
                    if (
                        isinstance(chosen, dict)
                        and isinstance(chosen.get("card_id"), str)
                        and chosen["card_id"].strip()
                    ):
                        self.sample_card_id = chosen["card_id"].strip()
                case _:
                    pass

        _think(0.4, 1.0)
        self.client.get(
            f"/api/v1/cards/{self.sample_card_id}",
            name="/api/v1/cards/{card_id}",
        )
        self.client.get(
            f"/api/v1/cards/{self.sample_card_id}/image",
            name="/api/v1/cards/{card_id}/image",
        )

    @task(2)
    def manage_profile_and_team(self) -> None:
        """Inspect player profile, owned collection, saved team, and occasionally validate team."""
        self.client.get(
            "/api/v1/player/profile",
            headers=self.headers,
            name="/api/v1/player/profile",
        )
        _think(0.4, 1.0)
        self.client.get(
            "/api/v1/collection",
            headers=self.headers,
            name="/api/v1/collection",
        )
        self.client.get(
            "/api/v1/team",
            headers=self.headers,
            name="/api/v1/team",
        )
        if len(self.team_ids) == 5 and _RNG.random() < 0.35:
            self.client.post(
                "/api/v1/team/validate",
                json={"card_instance_ids": self.team_ids},
                headers=self.headers,
                name="/api/v1/team/validate",
            )

    @task(2)
    def browse_campaign(self) -> None:
        """View the linear campaign map and unlocked encounters (US-17)."""
        self.client.get(
            "/api/v1/encounters",
            headers=self.headers,
            name="/api/v1/encounters",
        )

    def _next_turn_payload(
        self, snapshot: dict[str, Any], turn_index: int
    ) -> dict[str, Any] | None:
        """Choose the next valid duel action from the current DuelStateSnapshot."""
        match snapshot:
            case {"fsm_state": "GameOver"}:
                return None
            case {
                "fsm_state": "WaitReplacement",
                "player_active": list(p_active),
                "player_reserve": list(p_reserve),
            }:
                dead_slot = next(
                    (c for c in p_active if isinstance(c, dict) and not c.get("alive")),
                    None,
                )
                alive_res = next(
                    (c for c in p_reserve if isinstance(c, dict) and c.get("alive")),
                    None,
                )
                if dead_slot and alive_res:
                    return {
                        "action": "CHOOSE_CARD",
                        "out_instance_id": dead_slot["instance_id"],
                        "in_instance_id": alive_res["instance_id"],
                    }
                return {"action": "ESCAPE"}
            case {
                "fsm_state": "PlayerTurn",
                "player_active": list(p_active),
                "player_reserve": list(p_reserve),
                "enemy_active": list(e_active),
            }:
                alive_active = [
                    c for c in p_active if isinstance(c, dict) and c.get("alive")
                ]
                alive_reserve = [
                    c for c in p_reserve if isinstance(c, dict) and c.get("alive")
                ]
                alive_enemies = [
                    c for c in e_active if isinstance(c, dict) and c.get("alive")
                ]
                if not alive_active or not alive_enemies:
                    return {"action": "ESCAPE"}

                # Occasionally perform a tactical reserve swap on turn 2.
                if turn_index == 1 and alive_reserve and _RNG.random() < 0.25:
                    return {
                        "action": "SWAP_CARD",
                        "out_instance_id": alive_active[0]["instance_id"],
                        "in_instance_id": alive_reserve[0]["instance_id"],
                    }

                attacker = alive_active[0]
                target = alive_enemies[0]
                return {
                    "action": "ATTACK",
                    "attacker_instance_id": attacker["instance_id"],
                    "target_slot": int(target["slot"]),
                }
            case _:
                return {"action": "ESCAPE"}

    @task(3)
    def play_realistic_duel(self) -> None:
        """Play a realistic multi-turn duel with human think-time, then inspect recent history."""
        if len(self.team_ids) != 5:
            return

        start_res = self.client.post(
            "/api/v1/duels",
            json={
                "encounter_id": "stage_1",
                "active_instance_ids": self.team_ids[:3],
                "reserve_instance_ids": self.team_ids[3:5],
            },
            headers=self.headers,
            name="/api/v1/duels",
        )
        if start_res.status_code == 409:
            orphan_duel_id: str | None = None
            match _safe_json(start_res):
                case {"error": {"details": {"active_duel_id": str(active_id)}}} if (
                    active_id.strip()
                ):
                    orphan_duel_id = active_id.strip()
                case _:
                    active_res = self.client.get(
                        "/api/v1/duels/active",
                        headers=self.headers,
                        name="/api/v1/duels/active",
                    )
                    if active_res.status_code == 200:
                        match _safe_json(active_res):
                            case {"duel_id": str(active_id)} if active_id.strip():
                                orphan_duel_id = active_id.strip()
                            case _:
                                orphan_duel_id = None
            if orphan_duel_id:
                self.client.post(
                    f"/api/v1/duels/{orphan_duel_id}/action",
                    json={"action": "ESCAPE"},
                    headers=self.headers,
                    name="/api/v1/duels/{duel_id}/action",
                )
            return

        if start_res.status_code != 201:
            return

        snapshot = _safe_json(start_res)
        match snapshot:
            case {"duel_id": str(duel_id)} if duel_id.strip():
                duel_id = duel_id.strip()
            case _:
                return

        # Simulate checking active state on arena load (US-25).
        self.client.get(
            "/api/v1/duels/active",
            headers=self.headers,
            name="/api/v1/duels/active",
        )

        duel_finished = False
        for turn_idx in range(_MAX_DUEL_TURNS_PER_SESSION):
            if not isinstance(snapshot, dict):
                break
            payload = self._next_turn_payload(snapshot, turn_idx)
            if payload is None:
                duel_finished = True
                break

            _think(0.6, 1.4)
            action_res = self.client.post(
                f"/api/v1/duels/{duel_id}/action",
                json=payload,
                headers=self.headers,
                name="/api/v1/duels/{duel_id}/action",
            )
            if action_res.status_code != 200:
                break
            snapshot = _safe_json(action_res)
            match snapshot:
                case {"fsm_state": "GameOver"}:
                    duel_finished = True
                    break
                case _:
                    pass

        if not duel_finished:
            _think(0.4, 0.9)
            self.client.post(
                f"/api/v1/duels/{duel_id}/action",
                json={"action": "ESCAPE"},
                headers=self.headers,
                name="/api/v1/duels/{duel_id}/action",
            )

        self.client.get(
            "/api/v1/duels/history?limit=20",
            headers=self.headers,
            name="/api/v1/duels/history",
        )
