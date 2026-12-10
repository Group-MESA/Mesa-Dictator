"""Locust load test against the API Gateway."""

import uuid

from locust import HttpUser, between, task


class MonsterTamersPlayer(HttpUser):
    """Simulates a player browsing cards, checking profile, and playing a quick duel."""

    wait_time = between(1, 2)

    def on_start(self) -> None:
        # Local gateway uses a self-signed TLS cert.
        self.client.verify = False
        suffix = uuid.uuid4().hex[:8]
        self.username = f"perf_{suffix}"
        self.password = "PerfTest!1234"
        self.headers = {}

        # Register, log in, pick a faction, and save a 5-card starter team.
        reg_res = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": self.username,
                "password": self.password,
                "email": f"{self.username}@example.com",
            },
            name="/api/v1/auth/register",
        )
        if reg_res.status_code not in (200, 201):
            return

        tok_res = self.client.post(
            "/api/v1/auth/token",
            data={"username": self.username, "password": self.password},
            name="/api/v1/auth/token",
        )
        if tok_res.status_code == 200:
            token = tok_res.json().get("access_token")
            if token:
                self.headers = {"Authorization": f"Bearer {token}"}
                init_res = self.client.post(
                    "/api/v1/player/initialize",
                    json={"faction": "DX"},
                    headers=self.headers,
                    name="/api/v1/player/initialize",
                )
                if init_res.status_code in (200, 201):
                    starters = init_res.json().get("starter_cards", [])
                    ids = [c["instance_id"] for c in starters[:5]]
                    if len(ids) == 5:
                        self.team_ids = ids
                        self.client.put(
                            "/api/v1/team",
                            json={"card_instance_ids": ids},
                            headers=self.headers,
                            name="/api/v1/team",
                        )

    @task(3)
    def browse_cards(self) -> None:
        self.client.get("/api/v1/cards", name="/api/v1/cards")

    @task(2)
    def view_collection_and_profile(self) -> None:
        if not self.headers:
            return
        self.client.get(
            "/api/v1/player/profile",
            headers=self.headers,
            name="/api/v1/player/profile",
        )
        self.client.get(
            "/api/v1/collection", headers=self.headers, name="/api/v1/collection"
        )

    @task(2)
    def list_encounters(self) -> None:
        if not self.headers:
            return
        self.client.get(
            "/api/v1/encounters", headers=self.headers, name="/api/v1/encounters"
        )

    @task(1)
    def short_duel_flow(self) -> None:
        # Start stage 1, escape immediately, and fetch duel history.
        if not self.headers or not getattr(self, "team_ids", None):
            return
        start = self.client.post(
            "/api/v1/duels",
            json={
                "encounter_id": "stage_1",
                "active_instance_ids": self.team_ids[:3],
                "reserve_instance_ids": self.team_ids[3:5],
            },
            headers=self.headers,
            name="/api/v1/duels",
        )
        if start.status_code == 201:
            duel_id = start.json().get("duel_id")
            if duel_id:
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
