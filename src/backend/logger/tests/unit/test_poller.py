"""Unit tests for the background log poller (LogPoller).

Uses httpx.MockTransport to simulate upstream services, checking parallel
polling, cursor updates, duplicate handling, error isolation, and DB failures.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx

from src.backend.logger.app.config import Settings
from src.backend.logger.app.poller import LogPoller
from src.backend.logger.app.sanitizer import MASKED_VALUE
from src.backend.logger.app.security import INTERNAL_HEADER_NAME
from src.backend.logger.tests.unit.conftest import (
    EphemeralKeyBundle,
    InMemoryLogRepository,
)


def _make_settings(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    poll_targets: dict[str, str],
    *,
    poll_interval_seconds: float = 5.0,
    poll_batch_limit: int = 200,
) -> Settings:
    """Build test Settings targeting only the fake services needed by a test."""
    return Settings(
        mongo_uri="mongodb://logger_user:secret_mongo_pw@localhost:27017/mesa_logs?authSource=mesa_logs",
        mongo_db="mesa_logs",
        poll_interval_seconds=poll_interval_seconds,
        poll_batch_limit=poll_batch_limit,
        poll_timeout_seconds=2.0,
        poll_targets=poll_targets,  # type: ignore[arg-type]
        ca_cert_path=cert_files.ca_cert_path,
        jwt_public_key_path=cert_files.jwt_public_key_path,
        internal_service_token=internal_token,
        enable_background_poller=False,
    )


def test_poller_multi_service_pull_sanitization_and_cursor_progression(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    repo: InMemoryLogRepository,
) -> None:
    """Polls multiple services, cleans secrets before saving, and advances since_id."""
    settings = _make_settings(
        cert_files,
        internal_token,
        {
            "gateway": "https://gateway:8443",
            "login": "https://login:8002",
        },
        poll_batch_limit=150,
    )

    recorded_requests: list[tuple[str, str, str | None, str | None, str | None]] = []
    call_count = {"gateway": 0, "login": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        # Record outgoing request details so we can assert headers and cursor progression later.
        recorded_requests.append(
            (
                request.url.host,
                request.url.path,
                request.url.params.get("since_id"),
                request.url.params.get("limit"),
                request.headers.get(INTERNAL_HEADER_NAME),
            )
        )
        # First poll returns 2 events from gateway and 1 from login; second poll returns empty lists.
        if request.url.host == "gateway":
            call_count["gateway"] += 1
            if call_count["gateway"] == 1:
                return httpx.Response(
                    200,
                    json={
                        "next_cursor": 2,
                        "events": [
                            {
                                "service": "duels",  # Fake service name; must become "gateway"
                                "event_id": 1,
                                "timestamp": "2026-12-04T12:00:00Z",
                                "event_type": "GATEWAY_REQUEST",
                                "user_id": "user-a",
                                "message": "Token Bearer top-secret-jwt-value rejected",
                                "metadata": {
                                    "password": "my-password",
                                    "duel_id": "duel-7",
                                    "$where": "x",
                                },
                            },
                            {
                                "event_id": 2,
                                "timestamp": "2026-12-04T12:00:05Z",
                                "event_type": "GATEWAY_REQUEST",
                                "user_id": "user-b",
                                "metadata": {"wrapped_dek": "enc-dek-data"},
                            },
                        ],
                    },
                )
            return httpx.Response(200, json={"next_cursor": 2, "events": []})

        if request.url.host == "login":
            call_count["login"] += 1
            if call_count["login"] == 1:
                return httpx.Response(
                    200,
                    json={
                        "next_cursor": 5,
                        "events": [
                            {
                                "event_id": 5,
                                "timestamp": "2026-12-04T12:01:00Z",
                                "event_type": "USER_LOGIN",
                                "user_id": "user-a",
                                "metadata": {
                                    "access_token": "raw-jwt-abc",
                                    "deck": "starter",
                                },
                            }
                        ],
                    },
                )
            return httpx.Response(200, json={"next_cursor": 5, "events": []})

        return httpx.Response(404)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            poller = LogPoller(settings, repo, http_client=client)

            # Cycle 1: ingest 3 events across 2 services and store cursors 2 and 5.
            first_result = await poller.poll_once()
            assert first_result.polled_services == 2
            assert first_result.ingested == 3

            assert await repo.get_cursor("gateway") == 2
            assert await repo.get_cursor("login") == 5
            assert len(repo.events) == 3

            # Verify stored events have the real service name, masked secrets, and safe keys.
            gw_ev1 = repo.events[("gateway", 1)]
            assert gw_ev1.service == "gateway"
            assert gw_ev1.message is not None
            assert "top-secret-jwt-value" not in gw_ev1.message
            assert MASKED_VALUE in gw_ev1.message
            assert gw_ev1.metadata["password"] == MASKED_VALUE
            assert gw_ev1.metadata["duel_id"] == "duel-7"
            assert all(not k.startswith("$") for k in gw_ev1.metadata)

            gw_ev2 = repo.events[("gateway", 2)]
            assert gw_ev2.metadata["wrapped_dek"] == MASKED_VALUE

            login_ev = repo.events[("login", 5)]
            assert login_ev.metadata["access_token"] == MASKED_VALUE
            assert login_ev.metadata["deck"] == "starter"

            # Cycle 2: since_id now matches previous cursors, so 0 new events are stored.
            second_result = await poller.poll_once()
            assert second_result.polled_services == 2
            assert second_result.ingested == 0

            states = await repo.get_all_cursor_states()
            assert states["gateway"].last_error is None
            assert states["gateway"].last_success_at is not None
            assert states["login"].last_error is None
            assert states["login"].last_success_at is not None

    asyncio.run(_run())

    # Check that since_id moved from 0 to 2 (gateway) and 0 to 5 (login).
    assert len(recorded_requests) == 4
    first_poll_by_host = {
        host: (path, since_id, limit, tok)
        for host, path, since_id, limit, tok in recorded_requests[:2]
    }
    second_poll_by_host = {
        host: (path, since_id, limit, tok)
        for host, path, since_id, limit, tok in recorded_requests[2:]
    }

    assert first_poll_by_host["gateway"] == (
        "/internal/logs",
        "0",
        "150",
        internal_token,
    )
    assert first_poll_by_host["login"] == ("/internal/logs", "0", "150", internal_token)
    assert second_poll_by_host["gateway"] == (
        "/internal/logs",
        "2",
        "150",
        internal_token,
    )
    assert second_poll_by_host["login"] == (
        "/internal/logs",
        "5",
        "150",
        internal_token,
    )


def test_poller_idempotent_on_duplicate_and_overlapping_events(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    repo: InMemoryLogRepository,
) -> None:
    """Re-polling the same event IDs does not store duplicates or inflate ingested counts."""
    settings = _make_settings(
        cert_files,
        internal_token,
        {"cards_team": "https://cards_team:8003"},
    )

    # Three consecutive responses: initial 2 events, exact duplicate, then 1 overlap + 1 new.
    responses = [
        {
            "next_cursor": 2,
            "events": [
                {
                    "event_id": 1,
                    "timestamp": "2026-12-04T12:00:00Z",
                    "event_type": "PLAYER_INIT",
                    "user_id": "u-1",
                },
                {
                    "event_id": 2,
                    "timestamp": "2026-12-04T12:00:01Z",
                    "event_type": "TEAM_UPDATE",
                    "user_id": "u-1",
                },
            ],
        },
        # Exact duplicate batch
        {
            "next_cursor": 2,
            "events": [
                {
                    "event_id": 1,
                    "timestamp": "2026-12-04T12:00:00Z",
                    "event_type": "PLAYER_INIT",
                    "user_id": "u-1",
                },
                {
                    "event_id": 2,
                    "timestamp": "2026-12-04T12:00:01Z",
                    "event_type": "TEAM_UPDATE",
                    "user_id": "u-1",
                },
            ],
        },
        # Partial overlap: event_id 2 already exists, only event_id 3 is new
        {
            "next_cursor": 3,
            "events": [
                {
                    "event_id": 2,
                    "timestamp": "2026-12-04T12:00:01Z",
                    "event_type": "TEAM_UPDATE",
                    "user_id": "u-1",
                },
                {
                    "event_id": 3,
                    "timestamp": "2026-12-04T12:00:02Z",
                    "event_type": "TEAM_VALIDATE",
                    "user_id": "u-1",
                },
            ],
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=responses.pop(0))

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            poller = LogPoller(settings, repo, http_client=client)

            # First batch inserts both events (ingested == 2).
            r1 = await poller.poll_once()
            assert r1.ingested == 2
            assert len(repo.events) == 2

            # Identical batch inserts nothing (ingested == 0).
            r2 = await poller.poll_once()
            assert r2.ingested == 0
            assert len(repo.events) == 2

            # Overlapping batch skips event_id 2 and counts only event_id 3 (ingested == 1).
            r3 = await poller.poll_once()
            assert r3.ingested == 1
            assert len(repo.events) == 3
            assert await repo.get_cursor("cards_team") == 3

    asyncio.run(_run())


def test_poller_resilience_when_targets_fail_does_not_block_healthy_targets(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    repo: InMemoryLogRepository,
) -> None:
    """Connection errors, timeouts, 500s, or bad JSON on some targets leave healthy ones working."""
    settings = _make_settings(
        cert_files,
        internal_token,
        {
            "gateway": "https://gateway:8443",
            "registration": "https://registration:8001",
            "login": "https://login:8002",
            "cards_team": "https://cards_team:8003",
            "duels": "https://duels:8004",
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        # Simulate four different failure modes alongside one healthy target (gateway).
        match request.url.host:
            case "registration":
                raise httpx.ConnectError("Connection refused", request=request)
            case "login":
                raise httpx.ReadTimeout("Read timed out", request=request)
            case "cards_team":
                return httpx.Response(500, json={"error": "internal error"})
            case "duels":
                return httpx.Response(
                    200,
                    content=b"{not-valid-json",
                    headers={"content-type": "application/json"},
                )
            case "gateway":
                return httpx.Response(
                    200,
                    json={
                        "next_cursor": 10,
                        "events": [
                            {
                                "event_id": 10,
                                "timestamp": "2026-12-04T12:10:00Z",
                                "event_type": "HEALTH_OK",
                                "user_id": "u-9",
                            }
                        ],
                    },
                )
            case _:
                return httpx.Response(404)

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            poller = LogPoller(settings, repo, http_client=client)
            result = await poller.poll_once()

            # Gateway succeeds and moves to cursor 10 even though the other 4 services failed.
            assert result.polled_services == 5
            assert result.ingested == 1
            assert await repo.get_cursor("gateway") == 10

            states = await repo.get_all_cursor_states()
            assert states["gateway"].last_error is None
            assert states["gateway"].last_success_at is not None

            # Failed services keep cursor 0, record an error, and scrub any secrets from last_error.
            for failed_svc in ("registration", "login", "cards_team", "duels"):
                assert await repo.get_cursor(failed_svc) == 0  # type: ignore[arg-type]
                assert failed_svc in states
                assert states[failed_svc].last_cursor == 0
                assert states[failed_svc].last_success_at is None
                assert states[failed_svc].last_attempt_at is not None
                assert states[failed_svc].last_error
                assert internal_token not in states[failed_svc].last_error
                assert "secret_mongo_pw" not in states[failed_svc].last_error

    asyncio.run(_run())


def test_poller_rejects_invalid_payload_shape_without_advancing_cursor(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    repo: InMemoryLogRepository,
) -> None:
    """Malformed response payloads record an error and leave the cursor at 0."""
    settings = _make_settings(
        cert_files,
        internal_token,
        {"duels": "https://duels:8004"},
    )

    # Test missing keys, boolean next_cursor, negative next_cursor, and non-dict JSON.
    bad_payloads: list[Any] = [
        {"unexpected": "keys"},
        {"next_cursor": True, "events": []},
        {"next_cursor": -1, "events": []},
        ["not", "a", "dict"],
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=bad_payloads.pop(0))

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            poller = LogPoller(settings, repo, http_client=client)
            for _ in range(4):
                res = await poller.poll_once()
                assert res.ingested == 0
                assert await repo.get_cursor("duels") == 0
                states = await repo.get_all_cursor_states()
                assert states["duels"].last_error

    asyncio.run(_run())


def test_poller_does_not_advance_cursor_on_db_write_failure(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    repo: InMemoryLogRepository,
) -> None:
    """If saving to MongoDB fails, the cursor stays unchanged so events are retried next poll."""
    settings = _make_settings(
        cert_files,
        internal_token,
        {"gateway": "https://gateway:8443"},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "next_cursor": 7,
                "events": [
                    {
                        "event_id": 7,
                        "timestamp": "2026-12-04T12:15:00Z",
                        "event_type": "AUTH_OK",
                        "user_id": "u-1",
                    }
                ],
            },
        )

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            poller = LogPoller(settings, repo, http_client=client)

            # First attempt fails during DB insert: cursor must remain 0 so event 7 is not lost.
            repo.fail_on_insert = True
            failed_res = await poller.poll_once()
            assert failed_res.ingested == 0
            assert len(repo.events) == 0
            assert await repo.get_cursor("gateway") == 0
            states = await repo.get_all_cursor_states()
            assert states["gateway"].last_error
            assert states["gateway"].last_success_at is None

            # Once the DB recovers, the next poll saves event 7 and moves the cursor to 7.
            repo.fail_on_insert = False
            ok_res = await poller.poll_once()
            assert ok_res.ingested == 1
            assert len(repo.events) == 1
            assert await repo.get_cursor("gateway") == 7
            states = await repo.get_all_cursor_states()
            assert states["gateway"].last_error is None
            assert states["gateway"].last_success_at is not None

    asyncio.run(_run())


def test_poller_skips_malformed_item_and_supports_start_stop_lifecycle(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    repo: InMemoryLogRepository,
) -> None:
    """Bad items in a batch are skipped while valid ones are saved, and start/stop exits cleanly."""
    settings = _make_settings(
        cert_files,
        internal_token,
        {"login": "https://login:8002"},
        poll_interval_seconds=0.05,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        # Return 1 invalid event (bool event_id) plus 1 valid event in the same batch.
        return httpx.Response(
            200,
            json={
                "next_cursor": 3,
                "events": [
                    {
                        "event_id": True,
                        "timestamp": "2026-12-04T12:00:00Z",
                        "event_type": "BAD",
                    },
                    {
                        "event_id": 3,
                        "timestamp": datetime(
                            2026, 12, 4, 12, 0, 0, tzinfo=UTC
                        ).isoformat(),
                        "event_type": "LOGIN_OK",
                        "user_id": "u-5",
                    },
                ],
            },
        )

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            poller = LogPoller(settings, repo, http_client=client)
            # Start background loop briefly, let at least one cycle run, then stop cleanly.
            poller.start()
            await asyncio.sleep(0.12)
            await poller.stop()

            assert await repo.get_cursor("login") == 3
            assert ("login", 3) in repo.events
            assert len(repo.events) == 1

    asyncio.run(_run())


def test_poller_cursor_is_monotonic_when_target_reports_lower_cursor(
    cert_files: EphemeralKeyBundle,
    internal_token: str,
    repo: InMemoryLogRepository,
) -> None:
    """Saved cursor never moves backward even if a restarted target reports a smaller number."""
    settings = _make_settings(
        cert_files,
        internal_token,
        {"gateway": "https://gateway:8443"},
    )
    # Seed cursor at 25, then simulate a target returning next_cursor=3 after a restart.
    asyncio.run(
        repo.update_cursor(
            "gateway",
            25,
            datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC),
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"next_cursor": 3, "events": []})

    async def _run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            poller = LogPoller(settings, repo, http_client=client)
            res = await poller.poll_once()
            assert res.polled_services == 1
            assert res.ingested == 0
            # Cursor stays at 25 because effective_cursor uses max(last_cursor, next_cursor).
            assert await repo.get_cursor("gateway") == 25

    asyncio.run(_run())
