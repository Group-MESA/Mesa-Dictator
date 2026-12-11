"""Locust performance test targeting ONLY the public API Gateway (https://localhost:8443).

Usage:
    uv run locust -f tests/system/locust/locustfile.py --host https://localhost:8443

Notes:
    - Resolves the project root CA (``CA_CERT_PATH`` or ``secrets/ca.crt`` discovered from
      ancestor directories / CWD) for TLS verification, falling back to unverified TLS only
      when no CA file is available.
    - The API Gateway enforces per-IP rate limiting on ``POST /api/v1/auth/register`` and
      ``POST /api/v1/auth/token`` (default: 20 req / 60s). For high-concurrency local runs
      from ``127.0.0.1``, either use a modest spawn rate or raise ``AUTH_RATE_LIMIT_REQUESTS``
      on the Gateway container strictly during the benchmark.
"""

from __future__ import annotations

import math
import os
import time
import uuid
from pathlib import Path
from typing import Any

from locust import HttpUser, between, task

_MAX_RATE_LIMIT_RETRIES = 2
_MAX_RETRY_WAIT_SECONDS = 5.0


def _resolve_tls_verify() -> str | bool:
    """Resolve the TLS CA bundle path, falling back to False only if unavailable."""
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

    # Lazy import avoids importing ssl/urllib3 before gevent monkey-patching when loaded directly.
    import urllib3

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return False


def _safe_json(response: Any) -> Any:
    """Parse a JSON response body safely without raising on non-JSON payloads."""
    try:
        return response.json()
    except ValueError:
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


class MonsterTamersPlayer(HttpUser):
    """Simulated Monster Tamers player interacting exclusively with the API Gateway."""

    host = os.environ.get("GATEWAY_BASE_URL", "https://localhost:8443")
    wait_time = between(1, 2)

    def _post_auth_with_backoff(self, path: str, **kwargs: Any) -> Any:
        """Send an auth POST request with bounded retry on Gateway 429 rate-limit."""
        response = None
        for attempt in range(_MAX_RATE_LIMIT_RETRIES + 1):
            response = self.client.post(path, name=path, **kwargs)
            if response.status_code != 429 or attempt >= _MAX_RATE_LIMIT_RETRIES:
                return response
            time.sleep(_parse_retry_after(response))
        return response

    def on_start(self) -> None:
        """Register, log in, initialize faction/starters, and save a 5-card team."""
        self.client.verify = _resolve_tls_verify()
        suffix = uuid.uuid4().hex[:10]
        self.username = f"perf_{suffix}"
        self.password = "PerfTest!2026"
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
            return

        tok_res = self._post_auth_with_backoff(
            "/api/v1/auth/token",
            data={
                "grant_type": "password",
                "username": self.username,
                "password": self.password,
            },
        )
        if tok_res is None or tok_res.status_code != 200:
            return

        match _safe_json(tok_res):
            case {"access_token": str(token)} if token.strip():
                self.headers = {"Authorization": f"Bearer {token.strip()}"}
            case _:
                return

        init_res = self.client.post(
            "/api/v1/player/initialize",
            json={"faction": "DX"},
            headers=self.headers,
            name="/api/v1/player/initialize",
        )
        if init_res.status_code not in (200, 201):
            return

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

        if len(ids) == 5:
            team_res = self.client.put(
                "/api/v1/team",
                json={"card_instance_ids": ids},
                headers=self.headers,
                name="/api/v1/team",
            )
            if team_res.status_code == 200:
                self.team_ids = ids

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
    def browse_cards(self) -> None:
        """Browse the public card catalog and inspect a card detail page (US-10, US-11)."""
        res = self.client.get("/api/v1/cards", name="/api/v1/cards")
        if res.status_code == 200:
            match _safe_json(res):
                case {"cards": list(cards)} if cards:
                    first = cards[0]
                    if (
                        isinstance(first, dict)
                        and isinstance(first.get("card_id"), str)
                        and first["card_id"].strip()
                    ):
                        self.sample_card_id = first["card_id"].strip()
                case _:
                    pass

        self.client.get(
            f"/api/v1/cards/{self.sample_card_id}",
            name="/api/v1/cards/{card_id}",
        )

    @task(2)
    def view_profile_collection_and_team(self) -> None:
        """Read authenticated player profile, owned collection, and saved team."""
        if not self.headers:
            return
        self.client.get(
            "/api/v1/player/profile",
            headers=self.headers,
            name="/api/v1/player/profile",
        )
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

    @task(2)
    def list_encounters(self) -> None:
        """Query the linear campaign encounter list (US-17)."""
        if not self.headers:
            return
        self.client.get(
            "/api/v1/encounters",
            headers=self.headers,
            name="/api/v1/encounters",
        )

    @task(1)
    def short_duel_flow(self) -> None:
        """Start stage_1, check active resume, perform ATTACK + ESCAPE, and query history."""
        if not self.headers or len(self.team_ids) != 5:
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
            # Recover cleanly if a previous turn timed out before ESCAPE could close the duel.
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

        match _safe_json(start_res):
            case {"duel_id": str(duel_id)} if duel_id.strip():
                duel_id = duel_id.strip()
            case _:
                return

        self.client.get(
            "/api/v1/duels/active",
            headers=self.headers,
            name="/api/v1/duels/active",
        )
        attack_res = self.client.post(
            f"/api/v1/duels/{duel_id}/action",
            json={
                "action": "ATTACK",
                "attacker_instance_id": self.team_ids[0],
                "target_slot": 0,
            },
            headers=self.headers,
            name="/api/v1/duels/{duel_id}/action",
        )

        duel_finished = False
        if attack_res.status_code == 200:
            match _safe_json(attack_res):
                case {"fsm_state": "GameOver"}:
                    duel_finished = True
                case _:
                    pass

        if not duel_finished:
            self.client.post(
                f"/api/v1/duels/{duel_id}/action",
                json={"action": "ESCAPE"},
                headers=self.headers,
                name="/api/v1/duels/{duel_id}/action",
            )

        self.client.get(
            "/api/v1/duels/history",
            headers=self.headers,
            name="/api/v1/duels/history",
        )
