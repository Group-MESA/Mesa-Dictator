"""Unit tests for logger REST endpoints, access control, error format, and config loading."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from src.backend.logger.app.config import (
    DEFAULT_POLL_TARGETS,
    ConfigurationError,
    Settings,
    load_settings,
    parse_poll_targets,
)
from src.backend.logger.app.main import create_app
from src.backend.logger.app.poller import LogPoller
from src.backend.logger.app.schemas import LogEvent
from src.backend.logger.app.security import INTERNAL_HEADER_NAME
from src.backend.logger.tests.unit.conftest import (
    EphemeralKeyBundle,
    InMemoryLogRepository,
    JWTHelper,
)


def _assert_uniform_error(
    payload: dict[str, object],
    expected_code: str,
    expected_request_id: str | None = None,
) -> None:
    """Check that an error payload matches the project's standard ErrorResponse shape."""
    # Every error response must have {"error": {"code", "message", "details", "request_id"}}.
    assert set(payload.keys()) == {"error"}
    err = payload["error"]
    assert isinstance(err, dict)
    assert set(err.keys()) >= {"code", "message", "details", "request_id"}
    assert err["code"] == expected_code
    assert isinstance(err["message"], str) and err["message"]
    assert isinstance(err["request_id"], str) and err["request_id"]
    if expected_request_id is not None:
        assert err["request_id"] == expected_request_id


def _assert_security_headers(response: httpx.Response) -> None:
    """Check that all required HTTP security headers and X-Request-ID are set."""
    assert response.headers.get("strict-transport-security")
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("x-frame-options") == "DENY"
    assert response.headers.get("cache-control") == "no-store"
    assert response.headers.get("x-request-id")


def _seed_sample_events(repo: InMemoryLogRepository) -> None:
    """Insert four test events across two users and one system event without a user."""
    base_ts = datetime(2026, 12, 4, 12, 0, 0, tzinfo=UTC)
    # Events 1-2 belong to user-a, event 3 to user-b, and event 4 has user_id=None.
    events = [
        LogEvent(
            service="gateway",
            event_id=1,
            timestamp=base_ts,
            event_type="AUTH_LOGIN",
            level="INFO",
            user_id="user-a",
            request_id="req-1",
            message="User A logged in",
            metadata={"ip": "127.0.0.1"},
            ingested_at=base_ts + timedelta(seconds=1),
        ),
        LogEvent(
            service="duels",
            event_id=2,
            timestamp=base_ts + timedelta(seconds=10),
            event_type="DUEL_START",
            level="INFO",
            user_id="user-a",
            request_id="req-2",
            message="User A started duel",
            metadata={"stage": "stage_1"},
            ingested_at=base_ts + timedelta(seconds=11),
        ),
        LogEvent(
            service="gateway",
            event_id=3,
            timestamp=base_ts + timedelta(seconds=20),
            event_type="AUTH_LOGIN",
            level="INFO",
            user_id="user-b",
            request_id="req-3",
            message="User B logged in",
            metadata={},
            ingested_at=base_ts + timedelta(seconds=21),
        ),
        LogEvent(
            service="login",
            event_id=4,
            timestamp=base_ts + timedelta(seconds=30),
            event_type="SYSTEM_BOOT",
            level="INFO",
            user_id=None,
            request_id="req-4",
            message="System event without user",
            metadata={},
            ingested_at=base_ts + timedelta(seconds=31),
        ),
    ]
    asyncio.run(repo.insert_events_idempotent(events))


# ---------------------------------------------------------------------------
# /health, HTTP method checks, security headers, and error responses
# ---------------------------------------------------------------------------


def test_health_connected_and_degraded(
    logger_settings: Settings,
    repo: InMemoryLogRepository,
) -> None:
    """GET /health returns 200 when MongoDB responds and 503 when it is unreachable."""
    # Seed cursor state for gateway; unpolled services (like login) should still show cursor 0.
    asyncio.run(
        repo.update_cursor("gateway", 15, datetime(2026, 12, 4, 12, 5, 0, tzinfo=UTC))
    )
    app = create_app(settings=logger_settings, repo=repo)

    with TestClient(app) as client:
        # Healthy state: MongoDB responds and every configured target appears in services.
        repo.ping_ok = True
        ok_resp = client.get("/health")
        assert ok_resp.status_code == 200
        _assert_security_headers(ok_resp)
        ok_body = ok_resp.json()
        assert ok_body["status"] == "ok"
        assert ok_body["service"] == "logger"
        assert ok_body["mongodb_connected"] is True
        assert ok_body["poll_interval_seconds"] == logger_settings.poll_interval_seconds
        assert set(ok_body["services"].keys()) == set(
            logger_settings.poll_targets.keys()
        )
        assert ok_body["services"]["gateway"]["last_cursor"] == 15
        assert ok_body["services"]["gateway"]["last_error"] is None
        assert ok_body["services"]["login"]["last_cursor"] == 0

        # Degraded state: ping fails, so /health returns HTTP 503 with status="degraded".
        repo.ping_ok = False
        down_resp = client.get("/health")
        assert down_resp.status_code == 503
        _assert_security_headers(down_resp)
        down_body = down_resp.json()
        assert down_body["status"] == "degraded"
        assert down_body["service"] == "logger"
        assert down_body["mongodb_connected"] is False


def test_post_health_returns_405_with_uniform_error_and_request_id(
    logger_settings: Settings,
    repo: InMemoryLogRepository,
) -> None:
    """Wrong HTTP method on /health returns 405 METHOD_NOT_ALLOWED and echoes X-Request-ID."""
    app = create_app(settings=logger_settings, repo=repo)
    custom_req_id = "req-trace-123"

    with TestClient(app) as client:
        # Verify StarletteHTTPException 405 gets converted to our standard ErrorResponse + request ID.
        resp = client.post("/health", headers={"X-Request-ID": custom_req_id})
        assert resp.status_code == 405
        _assert_security_headers(resp)
        assert resp.headers.get("x-request-id") == custom_req_id
        _assert_uniform_error(resp.json(), "METHOD_NOT_ALLOWED", custom_req_id)


# ---------------------------------------------------------------------------
# /logs: authentication, per-user isolation, query filters, and validation
# ---------------------------------------------------------------------------


def test_get_logs_bearer_jwt_strictly_scoped_to_sub(
    logger_settings: Settings,
    repo: InMemoryLogRepository,
    jwt_helper: JWTHelper,
) -> None:
    """Bearer JWT callers can only read logs whose user_id matches claims['sub']."""
    _seed_sample_events(repo)
    app = create_app(settings=logger_settings, repo=repo)
    token_user_a = jwt_helper.valid(sub="user-a")

    with TestClient(app) as client:
        # User A should see only their 2 logs, sorted newest-first (event_id 2 before 1).
        resp = client.get(
            "/logs",
            headers={"Authorization": f"Bearer {token_user_a}"},
        )
        assert resp.status_code == 200
        _assert_security_headers(resp)
        body = resp.json()
        assert body["count"] == 2
        assert len(body["logs"]) == 2
        assert all(item["user_id"] == "user-a" for item in body["logs"])
        assert [item["event_id"] for item in body["logs"]] == [2, 1]

        # Filtering by service=gateway must still exclude user-b's gateway event.
        filtered = client.get(
            "/logs?service=gateway",
            headers={"Authorization": f"Bearer {token_user_a}"},
        )
        assert filtered.status_code == 200
        f_body = filtered.json()
        assert f_body["count"] == 1
        assert f_body["logs"][0]["user_id"] == "user-a"
        assert f_body["logs"][0]["service"] == "gateway"

        # A user with no logs gets an empty list, never another user's or system events.
        token_user_c = jwt_helper.valid(sub="user-c")
        empty_resp = client.get(
            "/logs",
            headers={"Authorization": f"Bearer {token_user_c}"},
        )
        assert empty_resp.status_code == 200
        assert empty_resp.json() == {"count": 0, "logs": []}


def test_get_logs_internal_token_returns_all_and_applies_filters(
    logger_settings: Settings,
    repo: InMemoryLogRepository,
    internal_token: str,
) -> None:
    """Internal callers with X-Internal-Service-Token can query all logs and apply filters."""
    _seed_sample_events(repo)
    app = create_app(settings=logger_settings, repo=repo)

    with TestClient(app) as client:
        # Without filters, internal callers receive all 4 events (user-a, user-b, and system).
        all_resp = client.get(
            "/logs",
            headers={INTERNAL_HEADER_NAME: internal_token},
        )
        assert all_resp.status_code == 200
        all_body = all_resp.json()
        assert all_body["count"] == 4
        assert [item["event_id"] for item in all_body["logs"]] == [4, 3, 2, 1]
        assert any(item["user_id"] is None for item in all_body["logs"])
        assert {item["user_id"] for item in all_body["logs"]} == {
            "user-a",
            "user-b",
            None,
        }

        # Combined filters (service + event_type + limit=1) return the newest match (event 3).
        filtered_resp = client.get(
            "/logs?service=gateway&event_type=AUTH_LOGIN&limit=1",
            headers={INTERNAL_HEADER_NAME: internal_token},
        )
        assert filtered_resp.status_code == 200
        f_body = filtered_resp.json()
        assert f_body["count"] == 1
        assert f_body["logs"][0]["event_id"] == 3
        assert f_body["logs"][0]["service"] == "gateway"
        assert f_body["logs"][0]["event_type"] == "AUTH_LOGIN"

        # Upper boundary limit=100 is accepted.
        max_limit_resp = client.get(
            "/logs?limit=100",
            headers={INTERNAL_HEADER_NAME: internal_token},
        )
        assert max_limit_resp.status_code == 200
        assert max_limit_resp.json()["count"] == 4


def test_get_logs_401_on_invalid_missing_and_fail_closed_auth(
    logger_settings: Settings,
    repo: InMemoryLogRepository,
    jwt_helper: JWTHelper,
    internal_token: str,
) -> None:
    """Missing, expired, invalid, or mismatched credentials return 401 UNAUTHORIZED."""
    _seed_sample_events(repo)
    app = create_app(settings=logger_settings, repo=repo)
    valid_jwt = jwt_helper.valid(sub="user-a")

    # Test every rejected auth pattern: missing, wrong scheme, expired/bad JWT, bad internal token.
    invalid_header_sets: list[dict[str, str]] = [
        {},
        {"Authorization": "Basic dXNlcjpwYXNz"},
        {"Authorization": "Bearer not-a-jwt"},
        {"Authorization": f"Bearer {jwt_helper.expired(sub='user-a')}"},
        {"Authorization": f"Bearer {jwt_helper.wrong_key(sub='user-a')}"},
        {"Authorization": f"Bearer {jwt_helper.wrong_token_type(sub='user-a')}"},
        {"Authorization": f"Bearer {jwt_helper.mint(sub='user-a', token_type=None)}"},
        {"Authorization": f"Bearer {jwt_helper.mint(sub=None, token_type='access')}"},
        {"Authorization": f"Bearer {jwt_helper.mint(sub='   ', token_type='access')}"},
        {INTERNAL_HEADER_NAME: "wrong-internal-token"},
        # Fail-closed check: a bad internal token must not fall back to a valid Bearer JWT.
        {
            INTERNAL_HEADER_NAME: f"{internal_token}-tampered",
            "Authorization": f"Bearer {valid_jwt}",
        },
    ]

    with TestClient(app) as client:
        for headers in invalid_header_sets:
            resp = client.get("/logs", headers=headers)
            assert resp.status_code == 401, (
                f"Expected 401 for headers={list(headers.keys())}"
            )
            _assert_security_headers(resp)
            _assert_uniform_error(resp.json(), "UNAUTHORIZED")


@pytest.mark.parametrize(
    "query_string",
    [
        "service=unknown_service",
        "limit=0",
        "limit=101",
        "limit=-5",
        "event_type=$ne",
        "event_type=invalid space",
        "event_type=drop;table",
    ],
)
def test_get_logs_422_on_invalid_query_parameters(
    logger_settings: Settings,
    repo: InMemoryLogRepository,
    internal_token: str,
    query_string: str,
) -> None:
    """Out-of-range limits, unknown services, or unsafe event_type strings return 422."""
    app = create_app(settings=logger_settings, repo=repo)

    with TestClient(app) as client:
        resp = client.get(
            f"/logs?{query_string}",
            headers={INTERNAL_HEADER_NAME: internal_token},
        )
        assert resp.status_code == 422
        _assert_security_headers(resp)
        _assert_uniform_error(resp.json(), "VALIDATION_ERROR")


# ---------------------------------------------------------------------------
# POST /logs/poll-now
# ---------------------------------------------------------------------------


def test_poll_now_200_with_valid_token_and_403_without_or_wrong_token(
    cert_files: EphemeralKeyBundle,
    repo: InMemoryLogRepository,
    jwt_helper: JWTHelper,
    internal_token: str,
) -> None:
    """POST /logs/poll-now needs a valid internal token (200) and rejects others with 403."""
    settings = Settings(
        mongo_uri="mongodb://logger_user:test_pw@localhost:27017/mesa_logs?authSource=mesa_logs",
        mongo_db="mesa_logs",
        poll_interval_seconds=5.0,
        poll_batch_limit=200,
        poll_timeout_seconds=2.0,
        poll_targets={"gateway": "https://gateway:8443"},
        ca_cert_path=cert_files.ca_cert_path,
        jwt_public_key_path=cert_files.jwt_public_key_path,
        internal_service_token=internal_token,
        enable_background_poller=False,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        # Return one event with a password field so we can verify cleaning runs on manual polls too.
        return httpx.Response(
            200,
            json={
                "next_cursor": 1,
                "events": [
                    {
                        "event_id": 1,
                        "timestamp": "2026-12-04T12:20:00Z",
                        "event_type": "MANUAL_POLL_EVENT",
                        "user_id": "user-a",
                        "metadata": {"password": "should-be-masked"},
                    }
                ],
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    poller = LogPoller(settings, repo, http_client=mock_http)
    app = create_app(settings=settings, repo=repo, poller=poller)

    try:
        with TestClient(app) as client:
            # Missing token, wrong token, or user JWT must all be rejected with 403.
            missing_resp = client.post("/logs/poll-now")
            assert missing_resp.status_code == 403
            _assert_uniform_error(missing_resp.json(), "INVALID_INTERNAL_TOKEN")

            wrong_resp = client.post(
                "/logs/poll-now",
                headers={INTERNAL_HEADER_NAME: "wrong-token"},
            )
            assert wrong_resp.status_code == 403
            _assert_uniform_error(wrong_resp.json(), "INVALID_INTERNAL_TOKEN")

            jwt_only_resp = client.post(
                "/logs/poll-now",
                headers={"Authorization": f"Bearer {jwt_helper.valid('user-a')}"},
            )
            assert jwt_only_resp.status_code == 403
            _assert_uniform_error(jwt_only_resp.json(), "INVALID_INTERNAL_TOKEN")

            # Valid internal token runs the poll, saves the event, and masks password.
            ok_resp = client.post(
                "/logs/poll-now",
                headers={INTERNAL_HEADER_NAME: internal_token},
            )
            assert ok_resp.status_code == 200
            _assert_security_headers(ok_resp)
            assert ok_resp.json() == {"polled_services": 1, "ingested": 1}
            assert ("gateway", 1) in repo.events
            assert repo.events[("gateway", 1)].metadata["password"] == "***"
    finally:
        # Close our injected MockTransport client cleanly after TestClient exits.
        asyncio.run(mock_http.aclose())


# ---------------------------------------------------------------------------
# Configuration checks (load_settings & parse_poll_targets)
# ---------------------------------------------------------------------------


def test_parse_poll_targets_valid_formats() -> None:
    """POLL_TARGETS supports default, JSON object, and comma-separated HTTPS formats."""
    assert parse_poll_targets(None) == DEFAULT_POLL_TARGETS
    assert parse_poll_targets("   ") == DEFAULT_POLL_TARGETS

    # Trailing slashes should be stripped cleanly in both JSON and CSV formats.
    json_parsed = parse_poll_targets(
        '{"gateway": "https://gateway:8443/", "login": "https://login:8002"}'
    )
    assert json_parsed == {
        "gateway": "https://gateway:8443",
        "login": "https://login:8002",
    }

    csv_parsed = parse_poll_targets(
        "gateway=https://gateway:8443///, duels=https://duels:8004"
    )
    assert csv_parsed == {
        "gateway": "https://gateway:8443",
        "duels": "https://duels:8004",
    }


@pytest.mark.parametrize(
    "raw_targets",
    [
        "{}",
        "[]",
        '{"unknown_svc": "https://unknown:8000"}',
        '{"gateway": "http://gateway:8443"}',
        "gateway=http://gateway:8443",
        "unknown_svc=https://unknown:8000",
        "malformed-no-equals",
        "gateway=",
        "=",
    ],
)
def test_parse_poll_targets_rejects_invalid_configs(raw_targets: str) -> None:
    """Plain HTTP URLs, unknown service names, or broken syntax raise ConfigurationError."""
    with pytest.raises(ConfigurationError):
        parse_poll_targets(raw_targets)


def test_load_settings_valid_and_fail_fast_errors(
    cert_files: EphemeralKeyBundle, tmp_path: Path
) -> None:
    """load_settings fails fast on missing env vars, missing files, bad URLs, or out-of-range numbers."""
    base_env = {
        "MONGO_URI": "mongodb://logger:pw@logger-mongo:27017/mesa_logs?authSource=mesa_logs",
        "MONGO_DB": "mesa_logs",
        "CA_CERT_PATH": str(cert_files.ca_cert_path),
        "JWT_PUBLIC_KEY_PATH": str(cert_files.jwt_public_key_path),
        "INTERNAL_SERVICE_TOKEN": "valid-internal-token",
        "POLL_INTERVAL_SECONDS": "5",
        "POLL_BATCH_LIMIT": "200",
        "POLL_TIMEOUT_SECONDS": "3",
        "POLL_TARGETS": "gateway=https://gateway:8443/,login=https://login:8002",
    }

    loaded = load_settings(base_env)
    assert loaded.mongo_db == "mesa_logs"
    assert loaded.poll_targets == {
        "gateway": "https://gateway:8443",
        "login": "https://login:8002",
    }

    # Missing or blank required env vars must fail at startup.
    for required_key in (
        "MONGO_URI",
        "CA_CERT_PATH",
        "JWT_PUBLIC_KEY_PATH",
        "INTERNAL_SERVICE_TOKEN",
    ):
        missing_env = {k: v for k, v in base_env.items() if k != required_key}
        with pytest.raises(ConfigurationError):
            load_settings(missing_env)

        empty_env = {**base_env, required_key: "   "}
        with pytest.raises(ConfigurationError):
            load_settings(empty_env)

    # Missing CA cert or JWT public key file must raise ConfigurationError.
    with pytest.raises(ConfigurationError):
        load_settings({**base_env, "CA_CERT_PATH": str(tmp_path / "missing-ca.crt")})

    with pytest.raises(ConfigurationError):
        load_settings(
            {**base_env, "JWT_PUBLIC_KEY_PATH": str(tmp_path / "missing-jwt.pem")}
        )

    # Passing a folder instead of a file must also fail.
    with pytest.raises(ConfigurationError):
        load_settings({**base_env, "CA_CERT_PATH": str(tmp_path)})

    # Plain HTTP or unknown target service names must be rejected.
    with pytest.raises(ConfigurationError):
        load_settings({**base_env, "POLL_TARGETS": "gateway=http://gateway:8443"})

    with pytest.raises(ConfigurationError):
        load_settings({**base_env, "POLL_TARGETS": "bogus=https://bogus:8000"})

    # Out-of-range or non-numeric poll settings must fail immediately.
    for bad_num_env in (
        {"POLL_INTERVAL_SECONDS": "0"},
        {"POLL_INTERVAL_SECONDS": "-1"},
        {"POLL_INTERVAL_SECONDS": "abc"},
        {"POLL_BATCH_LIMIT": "0"},
        {"POLL_BATCH_LIMIT": "501"},
        {"POLL_TIMEOUT_SECONDS": "0"},
    ):
        with pytest.raises(ConfigurationError):
            load_settings({**base_env, **bad_num_env})


def test_fastapi_native_telemetry_is_disabled(tmp_path: Path) -> None:
    """Verify logger and stub FastAPI apps disable native OpenTelemetry middleware."""
    # Check that the main logger FastAPI instance disables tracing, metrics, and logs.
    logger_app = create_app()
    assert logger_app._telemetry["tracing"] is False
    assert logger_app._telemetry["metrics"] is False
    assert logger_app._telemetry["logs"] is False

    # Dynamically load the Bruno stub target module (no __init__.py in tests/bruno).
    stub_path = (
        Path(__file__).resolve().parents[5]
        / "tests"
        / "bruno"
        / "components"
        / "logger"
        / "stub_target.py"
    )
    spec = importlib.util.spec_from_file_location("logger_stub_target", stub_path)
    assert spec is not None and spec.loader is not None
    # Register the module in sys.modules before exec so @dataclass resolves string annotations.
    stub_mod = importlib.util.module_from_spec(spec)
    sys.modules["logger_stub_target"] = stub_mod
    try:
        spec.loader.exec_module(stub_mod)
    finally:
        sys.modules.pop("logger_stub_target", None)

    # Instantiate the stub FastAPI app with minimal config and verify telemetry flags.
    stub_cfg = stub_mod.StubConfig(
        expected_header_value="test-token",
        tls_cert_path=tmp_path / "stub.crt",
        tls_key_path=tmp_path / "stub.key",
        user_a="user-a",
        user_b="user-b",
    )
    stub_app = stub_mod.create_stub_app(config=stub_cfg)
    assert stub_app._telemetry["tracing"] is False
    assert stub_app._telemetry["metrics"] is False
    assert stub_app._telemetry["logs"] is False

    # Exercise an HTTP GET /health request to confirm request handling succeeds cleanly.
    with TestClient(stub_app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
