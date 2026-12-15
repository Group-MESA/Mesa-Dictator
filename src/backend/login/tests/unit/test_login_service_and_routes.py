"""End-to-end FastAPI route and service unit tests for Login."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime

import httpx
import jwt
from fastapi.testclient import TestClient

from src.backend.logger.app.sanitizer import normalize_raw_event
from src.backend.login.app.bloom_client import INTERNAL_TOKEN_HEADER
from src.backend.login.app.config import Settings
from src.backend.login.app.log_buffer import (
    EVENT_BF_REFRESHED,
    EVENT_INTERNAL_AUTH_REJECTED,
    EVENT_LOGIN_BF_MISS,
    EVENT_LOGIN_FAILED_CREDENTIALS,
    EVENT_LOGIN_SUCCESS,
    EVENT_LOGOUT,
    AuditLogBuffer,
)
from src.backend.login.app.main import create_app
from src.backend.login.app.security import JWTManager
from src.backend.login.tests.unit.conftest import FakeAsyncRedis
from src.backend.registration.app.bloom import BloomFilter


class _StubRegistrationBackend:
    """Deterministic in-memory Registration backend for httpx.MockTransport."""

    def __init__(self) -> None:
        self.users: dict[str, tuple[str, str]] = {
            "ash_ketchum": ("11111111-1111-1111-1111-111111111111", "Pikachu!123"),
        }
        self.bf_version = 1
        self.bf_calls = 0
        self.verify_calls = 0
        self.force_verify_error: int | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/internal/bloom-filter":
            self.bf_calls += 1
            bf = BloomFilter(version=self.bf_version)
            bf.add_many(self.users.keys())
            return httpx.Response(200, json=bf.to_snapshot().to_dict())

        if request.url.path == "/internal/verify-credentials":
            self.verify_calls += 1
            if self.force_verify_error is not None:
                return httpx.Response(
                    self.force_verify_error,
                    json={"error": {"code": "UPSTREAM_FAIL", "message": "boom"}},
                )
            payload = json.loads(request.content.decode("utf-8"))
            uname = payload["username"]
            pw = payload["password"]
            record = self.users.get(uname)
            if record is not None and record[1] == pw:
                return httpx.Response(
                    200,
                    json={"valid": True, "user_id": record[0], "username": uname},
                )
            return httpx.Response(
                401,
                json={"error": {"code": "INVALID_CREDENTIALS", "message": "Invalid."}},
            )

        raise AssertionError(f"Unexpected upstream request path: {request.url.path}")


def _make_client(
    login_settings: Settings,
    fake_redis: FakeAsyncRedis,
    *,
    stub: _StubRegistrationBackend | None = None,
) -> tuple[TestClient, AuditLogBuffer, _StubRegistrationBackend, httpx.AsyncClient]:
    backend = stub or _StubRegistrationBackend()
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(backend.handler))
    buf = AuditLogBuffer(max_events=login_settings.log_buffer_maxlen)
    app = create_app(
        settings=login_settings,
        redis_client=fake_redis,  # type: ignore[arg-type]
        http_client=http_client,
        log_buffer=buf,
    )
    return TestClient(app), buf, backend, http_client


def test_health_security_headers_and_request_id(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _, _, _ = _make_client(login_settings, fake_redis)
    with client:
        ok = client.get("/health", headers={"X-Request-ID": "req-login-01"})
        assert ok.status_code == 200
        assert ok.json() == {"status": "ok", "service": "login"}
        assert ok.headers["X-Request-ID"] == "req-login-01"
        assert ok.headers["Strict-Transport-Security"].startswith("max-age=")
        assert ok.headers["X-Content-Type-Options"] == "nosniff"
        assert ok.headers["X-Frame-Options"] == "DENY"
        assert ok.headers["Cache-Control"] == "no-store"

        # Overlong X-Request-ID is replaced with a fresh UUID
        overlong = client.get("/health", headers={"X-Request-ID": "z" * 200})
        assert overlong.status_code == 200
        assert overlong.headers["X-Request-ID"] != "z" * 200
        uuid.UUID(overlong.headers["X-Request-ID"])

        # Method not allowed returns uniform ErrorResponse
        bad_method = client.post("/health")
        assert bad_method.status_code == 405
        assert bad_method.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_token_without_grant_type_and_jwks_verification(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, buf, stub, _ = _make_client(login_settings, fake_redis)
    with client:
        # Warmup ran during lifespan
        assert stub.bf_calls == 1

        # Locust-style POST /token without grant_type
        tok_resp = client.post(
            "/token",
            data={"username": "ash_ketchum", "password": "Pikachu!123"},
            headers={"X-Request-ID": "req-tok-1"},
        )
        assert tok_resp.status_code == 200
        tok_body = tok_resp.json()
        assert tok_body["token_type"] == "bearer"
        assert tok_body["expires_in"] == login_settings.jwt_ttl_seconds
        token = tok_body["access_token"]

        # Verify signature against live /.well-known/jwks.json
        jwks_resp = client.get("/.well-known/jwks.json")
        assert jwks_resp.status_code == 200
        keys = jwks_resp.json()["keys"]
        assert len(keys) == 1
        pub_key = jwt.algorithms.RSAAlgorithm.from_jwk(keys[0])
        claims = jwt.decode(token, pub_key, algorithms=["RS256"])  # type: ignore[arg-type]
        assert claims["sub"] == "11111111-1111-1111-1111-111111111111"
        assert claims["username"] == "ash_ketchum"
        assert claims["token_type"] == "access"

        # With explicit grant_type="password" also succeeds
        tok_resp2 = client.post(
            "/token",
            data={
                "grant_type": "password",
                "username": "ash_ketchum",
                "password": "Pikachu!123",
            },
        )
        assert tok_resp2.status_code == 200

        # LOGIN_SUCCESS logged without password or raw JWT
        events = buf.get_logs_payload(since_id=0, limit=50)["events"]
        assert any(ev["event_type"] == EVENT_LOGIN_SUCCESS for ev in events)
        dumped = json.dumps(events)
        assert "Pikachu!123" not in dumped
        assert token not in dumped


def test_token_validation_bf_miss_wrong_password_and_upstream_error(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, buf, stub, _ = _make_client(login_settings, fake_redis)
    with client:
        # Unsupported grant_type -> 422 without password echo
        bad_grant = client.post(
            "/token",
            data={
                "grant_type": "client_credentials",
                "username": "ash_ketchum",
                "password": "DoNotEchoPassword!",
            },
        )
        assert bad_grant.status_code == 422
        assert bad_grant.json()["error"]["code"] == "VALIDATION_ERROR"
        assert "DoNotEchoPassword!" not in bad_grant.text

        # Too-short password -> 422 without echoing secret
        short_pw = client.post(
            "/token",
            data={"username": "ash_ketchum", "password": "123"},
        )
        assert short_pw.status_code == 422
        assert short_pw.json()["error"]["code"] == "VALIDATION_ERROR"
        assert "123" not in short_pw.text

        # BF miss -> 401 with zero /internal/verify-credentials calls
        calls_before = stub.verify_calls
        miss = client.post(
            "/token",
            data={"username": "ghost_player", "password": "SomePassword!1"},
        )
        assert miss.status_code == 401
        assert miss.json()["error"]["code"] == "INVALID_CREDENTIALS"
        assert stub.verify_calls == calls_before

        # Known username + wrong password -> 401
        wrong_pw = client.post(
            "/token",
            data={"username": "ash_ketchum", "password": "WrongPassword!9"},
        )
        assert wrong_pw.status_code == 401
        assert wrong_pw.json()["error"]["code"] == "INVALID_CREDENTIALS"
        assert stub.verify_calls == calls_before + 1

        # Upstream error -> 503
        stub.force_verify_error = 500
        upstream = client.post(
            "/token",
            data={"username": "ash_ketchum", "password": "Pikachu!123"},
        )
        assert upstream.status_code == 503
        assert upstream.json()["error"]["code"] == "UPSTREAM_UNAVAILABLE"

        events = [
            e["event_type"]
            for e in buf.get_logs_payload(since_id=0, limit=50)["events"]
        ]
        assert EVENT_BF_REFRESHED in events
        assert EVENT_LOGIN_BF_MISS in events
        assert EVENT_LOGIN_FAILED_CREDENTIALS in events


def test_session_logout_and_internal_session_status_lifecycle(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, buf, _, _ = _make_client(login_settings, fake_redis)
    internal_headers = {INTERNAL_TOKEN_HEADER: login_settings.internal_service_token}

    with client:
        # Unauthenticated /session and /logout -> 401
        assert client.get("/session").status_code == 401
        assert client.post("/logout").status_code == 401
        assert (
            client.get("/session", headers={"Authorization": "Basic abc"}).status_code
            == 401
        )
        assert (
            client.get(
                "/session", headers={"Authorization": "Bearer not.a.jwt"}
            ).status_code
            == 401
        )

        # Login to obtain valid JWT
        login_res = client.post(
            "/token",
            data={"username": "ash_ketchum", "password": "Pikachu!123"},
        )
        assert login_res.status_code == 200
        token = login_res.json()["access_token"]
        auth_headers = {"Authorization": f"Bearer {token}"}

        # /session returns user_id, username, jti, expires_at
        sess_res = client.get("/session", headers=auth_headers)
        assert sess_res.status_code == 200
        sess_body = sess_res.json()
        assert sess_body["user_id"] == "11111111-1111-1111-1111-111111111111"
        assert sess_body["username"] == "ash_ketchum"
        jti = sess_body["jti"]
        assert sess_body["expires_at"].endswith("Z")

        # Internal session check -> active=True, revoked=False
        int_active = client.get(f"/internal/sessions/{jti}", headers=internal_headers)
        assert int_active.status_code == 200
        assert int_active.json() == {"jti": jti, "active": True, "revoked": False}

        # Logout revokes session
        logout_res = client.post("/logout", headers=auth_headers)
        assert logout_res.status_code == 200
        assert logout_res.json() == {"message": "Session revoked successfully."}

        # Token is rejected everywhere after logout (US-05)
        assert client.get("/session", headers=auth_headers).status_code == 401
        assert client.post("/logout", headers=auth_headers).status_code == 401

        # Internal session check -> active=False, revoked=True
        int_revoked = client.get(f"/internal/sessions/{jti}", headers=internal_headers)
        assert int_revoked.status_code == 200
        assert int_revoked.json() == {"jti": jti, "active": False, "revoked": True}

        # Unknown jti -> active=False, revoked=False
        int_unknown = client.get(
            "/internal/sessions/unknown-jti-000", headers=internal_headers
        )
        assert int_unknown.status_code == 200
        assert int_unknown.json() == {
            "jti": "unknown-jti-000",
            "active": False,
            "revoked": False,
        }

        # Bad internal token -> 403 and audited
        bad_int = client.get(
            f"/internal/sessions/{jti}",
            headers={INTERNAL_TOKEN_HEADER: "wrong-internal-token"},
        )
        assert bad_int.status_code == 403
        assert bad_int.json()["error"]["code"] == "INVALID_INTERNAL_TOKEN"

        events = [
            e["event_type"]
            for e in buf.get_logs_payload(since_id=0, limit=50)["events"]
        ]
        assert EVENT_LOGOUT in events
        assert EVENT_INTERNAL_AUTH_REJECTED in events


def test_expired_jwt_is_rejected_on_session_and_logout(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _, _, _ = _make_client(login_settings, fake_redis)
    manager = JWTManager.from_settings(login_settings)
    expired = manager.issue_access_token(
        user_id="11111111-1111-1111-1111-111111111111",
        username="ash_ketchum",
        now=int(time.time()) - login_settings.jwt_ttl_seconds - 60,
    )
    with client:
        headers = {"Authorization": f"Bearer {expired.access_token}"}
        assert client.get("/session", headers=headers).status_code == 401
        assert client.post("/logout", headers=headers).status_code == 401


def test_internal_logs_endpoint_pagination_validation_and_logger_contract(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _, _, _ = _make_client(login_settings, fake_redis)
    internal_headers = {INTERNAL_TOKEN_HEADER: login_settings.internal_service_token}

    with client:
        # Missing / invalid internal token -> 403
        no_tok = client.get("/internal/logs")
        assert no_tok.status_code == 403
        assert no_tok.json()["error"]["code"] == "INVALID_INTERNAL_TOKEN"

        # Invalid query params -> 422
        bad_query = client.get(
            "/internal/logs?since_id=-1&limit=999", headers=internal_headers
        )
        assert bad_query.status_code == 422
        assert bad_query.json()["error"]["code"] == "VALIDATION_ERROR"

        # Generate login + logout events
        tok = client.post(
            "/token",
            data={"username": "ash_ketchum", "password": "Pikachu!123"},
        ).json()["access_token"]
        client.post("/logout", headers={"Authorization": f"Bearer {tok}"})

        logs_resp = client.get(
            "/internal/logs?since_id=0&limit=50", headers=internal_headers
        )
        assert logs_resp.status_code == 200
        body = logs_resp.json()
        assert body["next_cursor"] >= 3
        assert len(body["events"]) >= 3

        dumped = json.dumps(body)
        assert "Pikachu!123" not in dumped
        assert tok not in dumped

        now = datetime.now(UTC)
        for ev in body["events"]:
            normalized = normalize_raw_event("login", ev, ingested_at=now)
            assert normalized is not None
            assert normalized.service == "login"


def test_unknown_route_404_and_unhandled_500_hide_internals(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _, _, _ = _make_client(login_settings, fake_redis)
    with client:
        not_found = client.get("/does-not-exist")
        assert not_found.status_code == 404
        assert not_found.json()["error"]["code"] == "NOT_FOUND"
        assert not_found.headers["X-Content-Type-Options"] == "nosniff"

    # Separate client raising inside a route to verify 500 sanitizer
    backend = _StubRegistrationBackend()
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(backend.handler))
    app = create_app(
        settings=login_settings,
        redis_client=fake_redis,  # type: ignore[arg-type]
        http_client=http_client,
    )

    @app.get("/boom-test")
    async def _boom() -> dict[str, str]:
        raise RuntimeError("sensitive internal trace marker")

    crash_client = TestClient(app, raise_server_exceptions=False)
    with crash_client:
        err = crash_client.get("/boom-test", headers={"X-Request-ID": "req-500"})
        assert err.status_code == 500
        assert err.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert err.json()["error"]["request_id"] == "req-500"
        assert "sensitive internal trace marker" not in err.text
        assert err.headers["X-Content-Type-Options"] == "nosniff"


def test_just_registered_user_recovers_after_bf_refresh_over_http(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, buf, stub, _ = _make_client(login_settings, fake_redis)
    with client:
        assert stub.bf_calls == 1

        # Simulate a new registration right after warmup (cache does not have it yet)
        stub.users["misty_fresh"] = (
            "99999999-9999-9999-9999-999999999999",
            "Starmie!99",
        )
        stub.bf_version = 2

        res = client.post(
            "/token",
            data={"username": "misty_fresh", "password": "Starmie!99"},
        )
        assert res.status_code == 200
        assert res.json()["token_type"] == "bearer"
        assert stub.bf_calls == 2
        assert stub.verify_calls == 1

        ev_types = [
            e["event_type"]
            for e in buf.get_logs_payload(since_id=0, limit=20)["events"]
        ]
        assert EVENT_BF_REFRESHED in ev_types
        assert EVENT_LOGIN_SUCCESS in ev_types


def test_redis_session_ttl_eviction_rejects_session_and_logout(
    login_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _, _, _ = _make_client(login_settings, fake_redis)
    internal_headers = {INTERNAL_TOKEN_HEADER: login_settings.internal_service_token}
    with client:
        tok_res = client.post(
            "/token",
            data={"username": "ash_ketchum", "password": "Pikachu!123"},
        )
        assert tok_res.status_code == 200
        token = tok_res.json()["access_token"]
        auth_headers = {"Authorization": f"Bearer {token}"}

        jti = client.get("/session", headers=auth_headers).json()["jti"]

        # Expire Redis session key before JWT exp clock runs out
        fake_redis.advance_time(float(login_settings.jwt_ttl_seconds + 1))

        sess_expired = client.get("/session", headers=auth_headers)
        assert sess_expired.status_code == 401
        assert sess_expired.json()["error"]["code"] == "INVALID_TOKEN"

        logout_expired = client.post("/logout", headers=auth_headers)
        assert logout_expired.status_code == 401
        assert logout_expired.json()["error"]["code"] == "INVALID_TOKEN"

        int_status = client.get(f"/internal/sessions/{jti}", headers=internal_headers)
        assert int_status.status_code == 200
        assert int_status.json() == {"jti": jti, "active": False, "revoked": False}
