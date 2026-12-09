"""End-to-end FastAPI route and service unit tests for Registration."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
import pytest

from src.backend.logger.app.sanitizer import normalize_raw_event
from src.backend.registration.app.bloom import BloomFilter, BloomFilterSnapshot
from src.backend.registration.app.config import Settings
from src.backend.registration.app.log_buffer import (
    EVENT_BF_SNAPSHOT_SERVED,
    EVENT_INTERNAL_AUTH_REJECTED,
    EVENT_REGISTER_CONFLICT,
    EVENT_USER_REGISTERED,
    EVENT_VERIFY_FAILED,
    EVENT_VERIFY_SUCCESS,
    AuditLogBuffer,
)
from src.backend.registration.app.main import create_app
from src.backend.registration.app.repository import RegistrationRepository
from tests.unit.registration.conftest import FakeAsyncRedis


def _make_client(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> tuple[TestClient, AuditLogBuffer]:
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    buf = AuditLogBuffer(max_events=test_settings.log_buffer_maxlen)
    app = create_app(settings=test_settings, repo=repo, log_buffer=buf)
    return TestClient(app), buf


def test_health_security_headers_and_request_id(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _ = _make_client(test_settings, fake_redis)
    with client:
        ok = client.get("/health", headers={"X-Request-ID": "req-simone-01"})
        assert ok.status_code == 200
        assert ok.json() == {"status": "ok", "service": "registration"}
        assert ok.headers["X-Request-ID"] == "req-simone-01"
        assert ok.headers["Strict-Transport-Security"].startswith("max-age=")
        assert ok.headers["X-Content-Type-Options"] == "nosniff"
        assert ok.headers["X-Frame-Options"] == "DENY"
        assert ok.headers["Cache-Control"] == "no-store"

        # Overlong X-Request-ID is replaced with a fresh UUID
        overlong = client.get("/health", headers={"X-Request-ID": "x" * 200})
        assert overlong.status_code == 200
        assert overlong.headers["X-Request-ID"] != "x" * 200
        uuid.UUID(overlong.headers["X-Request-ID"])

        # Method not allowed returns uniform ErrorResponse
        bad_method = client.post("/health")
        assert bad_method.status_code == 405
        body = bad_method.json()
        assert body["error"]["code"] == "METHOD_NOT_ALLOWED"
        assert body["error"]["request_id"] == bad_method.headers["X-Request-ID"]


def test_register_success_duplicate_and_validation(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _ = _make_client(test_settings, fake_redis)
    with client:
        res1 = client.post(
            "/register",
            json={
                "username": "simone_01",
                "password": "StrongPassword!123",
                "email": "simone@example.com",
            },
        )
        assert res1.status_code == 201
        d1 = res1.json()
        uuid.UUID(d1["user_id"])
        assert d1["username"] == "simone_01"
        assert d1["created_at"].endswith("Z")

        # Optional email=None
        res2 = client.post(
            "/register",
            json={"username": "mario_02", "password": "AnotherPassword!123"},
        )
        assert res2.status_code == 201
        assert res2.json()["username"] == "mario_02"

        # Duplicate username -> 409 USERNAME_ALREADY_EXISTS
        dup = client.post(
            "/register",
            json={"username": "simone_01", "password": "DifferentPassword!123"},
        )
        assert dup.status_code == 409
        assert dup.json()["error"]["code"] == "USERNAME_ALREADY_EXISTS"
        assert dup.json()["error"]["details"] == {"username": "simone_01"}

        # Validation failures must never echo rejected password back in 422 JSON
        leaked_pw = "short!"
        invalid_cases = [
            {"username": "ab", "password": "StrongPassword!123"},
            {"username": "bad-name!", "password": "StrongPassword!123"},
            {"username": "valid_user", "password": leaked_pw},
            {
                "username": "valid_user",
                "password": "StrongPassword!123",
                "email": "not-an-email",
            },
            {
                "username": "valid_user",
                "password": "StrongPassword!123",
                "extra_field": "forbidden",
            },
        ]
        for payload in invalid_cases:
            bad = client.post("/register", json=payload)
            assert bad.status_code == 422
            err = bad.json()["error"]
            assert err["code"] == "VALIDATION_ERROR"
            assert leaked_pw not in bad.text


def test_bloom_filter_and_verify_credentials_endpoints(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _ = _make_client(test_settings, fake_redis)
    internal_headers = {
        "X-Internal-Service-Token": test_settings.internal_service_token
    }

    with client:
        # Internal auth checks (403 without/wrong token)
        no_tok = client.get("/internal/bloom-filter")
        assert no_tok.status_code == 403
        assert no_tok.json()["error"]["code"] == "INVALID_INTERNAL_TOKEN"

        bad_tok = client.post(
            "/internal/verify-credentials",
            json={"username": "simone_01", "password": "StrongPassword!123"},
            headers={"X-Internal-Service-Token": "wrong-token"},
        )
        assert bad_tok.status_code == 403
        assert bad_tok.json()["error"]["code"] == "INVALID_INTERNAL_TOKEN"

        # Register user then inspect Bloom Filter snapshot
        reg = client.post(
            "/register",
            json={
                "username": "enrico_99",
                "password": "StrongPassword!123",
                "email": "enrico@mesa.it",
            },
        )
        assert reg.status_code == 201
        uid = reg.json()["user_id"]

        bf_res = client.get("/internal/bloom-filter", headers=internal_headers)
        assert bf_res.status_code == 200
        snap = BloomFilterSnapshot.from_dict(bf_res.json())
        bf = BloomFilter.from_snapshot(snap)
        assert bf.might_contain("enrico_99") is True

        # Verify credentials: valid -> 200
        ok = client.post(
            "/internal/verify-credentials",
            json={"username": "enrico_99", "password": "StrongPassword!123"},
            headers=internal_headers,
        )
        assert ok.status_code == 200
        assert ok.json() == {
            "valid": True,
            "user_id": uid,
            "username": "enrico_99",
        }

        # Verify credentials: wrong password -> 401
        wrong_pw = client.post(
            "/internal/verify-credentials",
            json={"username": "enrico_99", "password": "WrongPassword!123"},
            headers=internal_headers,
        )
        assert wrong_pw.status_code == 401
        assert wrong_pw.json()["error"]["code"] == "INVALID_CREDENTIALS"

        # Verify credentials: missing user -> 401
        missing = client.post(
            "/internal/verify-credentials",
            json={"username": "nobody_here", "password": "StrongPassword!123"},
            headers=internal_headers,
        )
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "INVALID_CREDENTIALS"

        # Validation error on extra field -> 422
        extra = client.post(
            "/internal/verify-credentials",
            json={
                "username": "enrico_99",
                "password": "StrongPassword!123",
                "role": "admin",
            },
            headers=internal_headers,
        )
        assert extra.status_code == 422
        assert extra.json()["error"]["code"] == "VALIDATION_ERROR"


def test_internal_logs_endpoint_pagination_and_logger_contract(
    test_settings: Settings, fake_redis: FakeAsyncRedis
) -> None:
    client, _ = _make_client(test_settings, fake_redis)
    internal_headers = {
        "X-Internal-Service-Token": test_settings.internal_service_token
    }
    secret_pw = "MySuperSecretPassword!777"
    secret_email = "private.audit@example.com"

    with client:
        # 1. Trigger INTERNAL_AUTH_REJECTED
        assert client.get("/internal/logs").status_code == 403
        # 2. Trigger USER_REGISTERED
        assert (
            client.post(
                "/register",
                json={
                    "username": "antonio_7",
                    "password": secret_pw,
                    "email": secret_email,
                },
            ).status_code
            == 201
        )
        # 3. Trigger REGISTER_CONFLICT
        assert (
            client.post(
                "/register",
                json={"username": "antonio_7", "password": secret_pw},
            ).status_code
            == 409
        )
        # 4. Trigger BF_SNAPSHOT_SERVED
        assert (
            client.get("/internal/bloom-filter", headers=internal_headers).status_code
            == 200
        )
        # 5. Trigger VERIFY_SUCCESS
        assert (
            client.post(
                "/internal/verify-credentials",
                json={"username": "antonio_7", "password": secret_pw},
                headers=internal_headers,
            ).status_code
            == 200
        )
        # 6. Trigger VERIFY_FAILED
        assert (
            client.post(
                "/internal/verify-credentials",
                json={"username": "antonio_7", "password": "WrongPassword!999"},
                headers=internal_headers,
            ).status_code
            == 401
        )

        # Invalid query parameters -> 422
        assert (
            client.get(
                "/internal/logs?since_id=-1", headers=internal_headers
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/internal/logs?limit=501", headers=internal_headers
            ).status_code
            == 422
        )

        # Paginated pull
        page1 = client.get("/internal/logs?since_id=0&limit=3", headers=internal_headers)
        assert page1.status_code == 200
        d1 = page1.json()
        assert d1["next_cursor"] == 3
        assert len(d1["events"]) == 3

        page2 = client.get(
            f"/internal/logs?since_id={d1['next_cursor']}&limit=200",
            headers=internal_headers,
        )
        assert page2.status_code == 200
        d2 = page2.json()
        all_events = d1["events"] + d2["events"]

        assert [e["event_type"] for e in all_events] == [
            EVENT_INTERNAL_AUTH_REJECTED,
            EVENT_USER_REGISTERED,
            EVENT_REGISTER_CONFLICT,
            EVENT_BF_SNAPSHOT_SERVED,
            EVENT_VERIFY_SUCCESS,
            EVENT_VERIFY_FAILED,
        ]

        # Zero secret/PII leakage across serialized logs + logger sanitizer contract
        raw_text = page1.text + page2.text
        assert secret_pw not in raw_text
        assert secret_email not in raw_text
        assert test_settings.password_pepper not in raw_text
        assert test_settings.internal_service_token not in raw_text

        for ev in all_events:
            normalized = normalize_raw_event("registration", ev)
            assert normalized is not None
            assert normalized.service == "registration"


def test_unknown_route_404_and_unhandled_500_hide_internals(
    test_settings: Settings,
    fake_redis: FakeAsyncRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = RegistrationRepository(test_settings, fake_redis)  # type: ignore[arg-type]
    buf = AuditLogBuffer(max_events=test_settings.log_buffer_maxlen)
    app = create_app(settings=test_settings, repo=repo, log_buffer=buf)

    with TestClient(app, raise_server_exceptions=False) as client:
        not_found = client.get("/does-not-exist")
        assert not_found.status_code == 404
        assert not_found.json()["error"]["code"] == "NOT_FOUND"
        assert not_found.headers["X-Content-Type-Options"] == "nosniff"
        assert not_found.headers["X-Frame-Options"] == "DENY"

        async def _boom() -> object:
            raise RuntimeError("sensitive-db-trace")

        monkeypatch.setattr(repo, "get_bloom_snapshot", _boom)
        internal_err = client.get(
            "/internal/bloom-filter",
            headers={
                "X-Internal-Service-Token": test_settings.internal_service_token
            },
        )
        assert internal_err.status_code == 500
        err_body = internal_err.json()
        assert err_body["error"]["code"] == "INTERNAL_SERVER_ERROR"
        assert "sensitive-db-trace" not in internal_err.text
        assert internal_err.headers["X-Content-Type-Options"] == "nosniff"
