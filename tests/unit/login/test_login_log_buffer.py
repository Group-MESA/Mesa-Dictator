"""Unit tests for Login AuditLogBuffer and logger contract compatibility."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import pytest

from src.backend.logger.app.sanitizer import normalize_raw_event
from src.backend.login.app.log_buffer import (
    EVENT_BF_REFRESHED,
    EVENT_INTERNAL_AUTH_REJECTED,
    EVENT_LOGIN_BF_MISS,
    EVENT_LOGIN_FAILED_CREDENTIALS,
    EVENT_LOGIN_SUCCESS,
    EVENT_LOGOUT,
    AuditLogBuffer,
)


def test_record_and_paginate_all_canonical_event_types() -> None:
    buf = AuditLogBuffer(max_events=100)
    uid = str(uuid.uuid4())
    req_id = f"req-{uuid.uuid4()}"

    event_types = (
        EVENT_BF_REFRESHED,
        EVENT_LOGIN_SUCCESS,
        EVENT_LOGIN_BF_MISS,
        EVENT_LOGIN_FAILED_CREDENTIALS,
        EVENT_LOGOUT,
        EVENT_INTERNAL_AUTH_REJECTED,
    )
    for idx, ev_type in enumerate(event_types, start=1):
        recorded = buf.record(
            event_type=ev_type,
            level="info" if ev_type != EVENT_INTERNAL_AUTH_REJECTED else "warning",
            user_id=uid if ev_type in (EVENT_LOGIN_SUCCESS, EVENT_LOGOUT) else None,
            request_id=req_id,
            message=f"Event {ev_type}",
            metadata={"username": "ash_ketchum", "bf_version": idx},
        )
        assert recorded["event_id"] == idx
        assert recorded["service"] == "login"
        assert recorded["timestamp"].endswith("Z")

    page1 = buf.get_logs_payload(since_id=0, limit=2)
    assert page1["next_cursor"] == 2
    assert [e["event_type"] for e in page1["events"]] == [
        EVENT_BF_REFRESHED,
        EVENT_LOGIN_SUCCESS,
    ]

    page2 = buf.get_logs_payload(since_id=page1["next_cursor"], limit=10)
    assert page2["next_cursor"] == 6
    assert [e["event_type"] for e in page2["events"]] == [
        EVENT_LOGIN_BF_MISS,
        EVENT_LOGIN_FAILED_CREDENTIALS,
        EVENT_LOGOUT,
        EVENT_INTERNAL_AUTH_REJECTED,
    ]

    # Caught-up poll preserves cursor
    assert buf.get_logs_payload(since_id=6, limit=200) == {
        "next_cursor": 6,
        "events": [],
    }

    # Empty buffer preserves ahead since_id
    fresh = AuditLogBuffer()
    assert fresh.get_logs_payload(since_id=25, limit=200) == {
        "next_cursor": 25,
        "events": [],
    }


def test_ring_buffer_eviction_preserves_monotonic_ids() -> None:
    buf = AuditLogBuffer(max_events=3)
    for i in range(1, 6):
        buf.record(event_type=EVENT_BF_REFRESHED, metadata={"bf_version": i})

    payload = buf.get_logs_payload(since_id=0, limit=200)
    assert payload["next_cursor"] == 5
    assert [ev["event_id"] for ev in payload["events"]] == [3, 4, 5]


def test_defensive_immutability_sensitive_omission_and_jwt_scrubbing() -> None:
    buf = AuditLogBuffer()
    sample_jwt = (
        "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ.signature_part_xyz"
    )
    input_meta = {
        "username": "misty_water",
        "jti": "11111111-1111-1111-1111-111111111111",
        "bf_version": 2,
        "password": "ClearTextPassword!1",
        "access_token": sample_jwt,
        "accessToken": sample_jwt,
        "authorization": f"Bearer {sample_jwt}",
        "X-Internal-Service-Token": "internal-secret",
        "privateKey": "-----BEGIN PRIVATE KEY-----",
        "note": f"Attempted login with raw jwt {sample_jwt}",
        "nested": {
            "secret": "nested-secret",
            "credentials": {"pwd": "123"},
            "safe_note": "kept",
        },
        "items": [{"token": "drop-me", "status": "ok"}],
    }

    ev = buf.record(
        event_type=EVENT_LOGIN_SUCCESS,
        user_id="u-1",
        message=f"Rejected {sample_jwt}",
        metadata=input_meta,
    )

    input_meta["username"] = "mutated_caller"
    ev["metadata"]["username"] = "mutated_returned"

    pulled = buf.get_logs_payload(since_id=0, limit=10)
    assert len(pulled["events"]) == 1
    stored = pulled["events"][0]
    stored_meta = stored["metadata"]

    assert stored_meta["username"] == "misty_water"
    assert stored_meta["jti"] == "11111111-1111-1111-1111-111111111111"
    assert stored_meta["nested"] == {"safe_note": "kept"}
    assert stored_meta["items"] == [{"status": "ok"}]
    assert "[REDACTED_JWT]" in stored_meta["note"]
    assert "[REDACTED_JWT]" in stored["message"]

    serialized = json.dumps(pulled)
    assert sample_jwt not in serialized
    assert "ClearTextPassword!1" not in serialized
    assert "internal-secret" not in serialized


def test_events_pass_logger_sanitizer_contract() -> None:
    buf = AuditLogBuffer()
    raw_event = buf.record(
        event_type=EVENT_LOGOUT,
        level="INFO",
        user_id="22222222-2222-2222-2222-222222222222",
        request_id="req-logout-1",
        message="Session revoked successfully.",
        metadata={"jti": "jti-123", "remaining_ttl": 900},
    )

    normalized = normalize_raw_event("login", raw_event, ingested_at=datetime.now(UTC))
    assert normalized is not None
    assert normalized.service == "login"
    assert normalized.event_id == 1
    assert normalized.event_type == EVENT_LOGOUT
    assert normalized.user_id == "22222222-2222-2222-2222-222222222222"
    assert normalized.metadata == {"jti": "jti-123", "remaining_ttl": 900}


@pytest.mark.parametrize("bad_size", [0, -1, True])
def test_invalid_buffer_size_raises_value_error(bad_size: int | bool) -> None:
    with pytest.raises(ValueError, match="max_events"):
        AuditLogBuffer(max_events=bad_size)


def test_invalid_record_and_pagination_arguments() -> None:
    with pytest.raises(ValueError, match="service_name"):
        AuditLogBuffer(service_name="   ")

    buf = AuditLogBuffer()
    with pytest.raises(ValueError, match="event_type"):
        buf.record(event_type="   ")

    with pytest.raises(TypeError, match="mapping"):
        buf.record(event_type=EVENT_LOGIN_SUCCESS, metadata=["not-a-dict"])  # type: ignore[arg-type]

    for kwargs in (
        {"since_id": -1},
        {"since_id": True},
        {"limit": 0},
        {"limit": 501},
        {"limit": True},
    ):
        with pytest.raises(ValueError):
            buf.read_since(**kwargs)  # type: ignore[arg-type]

    # Deep nesting is safely truncated
    deep: dict[str, object] = {"leaf": "ok"}
    for _ in range(12):
        deep = {"child": deep}
    ev = buf.record(event_type=EVENT_BF_REFRESHED, metadata=deep)
    assert "TRUNCATED" in json.dumps(ev["metadata"])
