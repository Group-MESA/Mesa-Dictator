"""Unit tests for Registration AuditLogBuffer and logger contract compatibility."""

from __future__ import annotations

import uuid

import pytest

from src.backend.logger.app.sanitizer import normalize_raw_event
from src.backend.registration.app.log_buffer import (
    EVENT_BF_SNAPSHOT_SERVED,
    EVENT_INTERNAL_AUTH_REJECTED,
    EVENT_REGISTER_CONFLICT,
    EVENT_USER_REGISTERED,
    EVENT_VERIFY_FAILED,
    EVENT_VERIFY_SUCCESS,
    AuditLogBuffer,
)


def test_record_and_paginate_all_canonical_event_types() -> None:
    buf = AuditLogBuffer(max_events=100)
    uid = str(uuid.uuid4())
    req_id = f"req-{uuid.uuid4()}"

    event_types = (
        EVENT_USER_REGISTERED,
        EVENT_REGISTER_CONFLICT,
        EVENT_VERIFY_SUCCESS,
        EVENT_VERIFY_FAILED,
        EVENT_BF_SNAPSHOT_SERVED,
        EVENT_INTERNAL_AUTH_REJECTED,
    )
    for idx, ev_type in enumerate(event_types, start=1):
        recorded = buf.record(
            event_type=ev_type,
            level="info" if ev_type != EVENT_INTERNAL_AUTH_REJECTED else "warning",
            user_id=uid if idx in (1, 3) else None,
            request_id=req_id,
            message=f"Event {ev_type}",
            metadata={"username": "simone_01", "bf_version": idx},
        )
        assert recorded["event_id"] == idx
        assert recorded["service"] == "registration"
        assert recorded["timestamp"].endswith("Z")

    page1 = buf.get_logs_payload(since_id=0, limit=2)
    assert page1["next_cursor"] == 2
    assert [e["event_type"] for e in page1["events"]] == [
        EVENT_USER_REGISTERED,
        EVENT_REGISTER_CONFLICT,
    ]

    page2 = buf.get_logs_payload(since_id=page1["next_cursor"], limit=10)
    assert page2["next_cursor"] == 6
    assert [e["event_type"] for e in page2["events"]] == [
        EVENT_VERIFY_SUCCESS,
        EVENT_VERIFY_FAILED,
        EVENT_BF_SNAPSHOT_SERVED,
        EVENT_INTERNAL_AUTH_REJECTED,
    ]

    # Caught-up poll returns empty events without regressing cursor
    empty_poll = buf.get_logs_payload(since_id=6, limit=200)
    assert empty_poll == {"next_cursor": 6, "events": []}

    # Empty buffer with ahead cursor preserves since_id
    fresh = AuditLogBuffer()
    assert fresh.get_logs_payload(since_id=42, limit=200) == {
        "next_cursor": 42,
        "events": [],
    }


def test_ring_buffer_eviction_preserves_monotonic_ids() -> None:
    buf = AuditLogBuffer(max_events=3)
    for i in range(1, 6):
        buf.record(event_type=EVENT_BF_SNAPSHOT_SERVED, metadata={"bf_version": i})

    payload = buf.get_logs_payload(since_id=0, limit=200)
    assert payload["next_cursor"] == 5
    assert [ev["event_id"] for ev in payload["events"]] == [3, 4, 5]


def test_defensive_immutability_and_sensitive_field_omission() -> None:
    buf = AuditLogBuffer()
    input_meta = {
        "username": "simone_01",
        "bf_version": 4,
        "hash_count": 5,
        "reason": "duplicate",
        "password": "ClearTextPassword!1",
        "email": "simone@example.com",
        "user_dek": "raw-dek-bytes",
        "wrapped_dek": "wrapped-dek",
        "kdf_salt": "salt-bytes",
        "password_pepper": "pepper-value",
        "password_hash": "$argon2id$...",
        "X-Internal-Service-Token": "internal-secret",
        "authorization": "Bearer abc.def.ghi",
        "accessToken": "jwt-value",
        "nested": {
            "secret": "nested-secret",
            "credentials": {"pwd": "123"},
            "safe_note": "kept",
        },
        "items": [{"email": "drop-me@x.it", "status": "ok"}],
    }

    ev = buf.record(event_type=EVENT_USER_REGISTERED, metadata=input_meta)

    # Mutate caller input & returned snapshot; buffer must stay unaffected
    input_meta["username"] = "mutated_caller"
    ev["metadata"]["username"] = "mutated_returned"

    pulled = buf.get_logs_payload(since_id=0, limit=10)
    assert len(pulled["events"]) == 1
    stored_meta = pulled["events"][0]["metadata"]

    assert stored_meta["username"] == "simone_01"
    assert stored_meta["bf_version"] == 4
    assert stored_meta["hash_count"] == 5
    assert stored_meta["reason"] == "duplicate"
    assert stored_meta["nested"] == {"safe_note": "kept"}
    assert stored_meta["items"] == [{"status": "ok"}]

    for forbidden in (
        "password",
        "email",
        "user_dek",
        "wrapped_dek",
        "kdf_salt",
        "password_pepper",
        "password_hash",
        "X-Internal-Service-Token",
        "authorization",
        "accessToken",
    ):
        assert forbidden not in stored_meta


def test_events_pass_logger_sanitizer_contract() -> None:
    buf = AuditLogBuffer()
    uid = str(uuid.uuid4())
    req_id = "req-12345"

    buf.record(
        event_type=EVENT_USER_REGISTERED,
        level="info",
        user_id=uid,
        request_id=req_id,
        message="Player registered",
        metadata={"username": "mario_1", "bf_version": 2},
    )
    buf.record(
        event_type=EVENT_VERIFY_FAILED,
        level="warning",
        request_id=req_id,
        message="Invalid credentials",
        metadata={"username": "mario_1", "reason": "bad_password"},
    )

    payload = buf.get_logs_payload(since_id=0, limit=200)
    assert payload["next_cursor"] == 2
    for raw_event in payload["events"]:
        normalized = normalize_raw_event("registration", raw_event)
        assert normalized is not None
        assert normalized.service == "registration"
        assert normalized.event_id == raw_event["event_id"]
        assert normalized.event_type == raw_event["event_type"]
        assert normalized.user_id == raw_event["user_id"]
        assert normalized.request_id == req_id
        assert normalized.metadata == raw_event["metadata"]


@pytest.mark.parametrize("bad_max", [0, -1, True])
def test_invalid_buffer_size_raises_value_error(bad_max: int | bool) -> None:
    with pytest.raises(ValueError):
        AuditLogBuffer(max_events=bad_max)


def test_invalid_record_and_pagination_arguments() -> None:
    buf = AuditLogBuffer()

    with pytest.raises(ValueError, match="event_type"):
        buf.record(event_type="   ")

    with pytest.raises(ValueError, match="since_id"):
        buf.read_since(since_id=-1)

    with pytest.raises(ValueError, match="since_id"):
        buf.read_since(since_id=True)  # type: ignore[arg-type]

    for bad_limit in (0, 501, False):
        with pytest.raises(ValueError, match="limit"):
            buf.read_since(limit=bad_limit)  # type: ignore[arg-type]
