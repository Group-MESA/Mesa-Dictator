"""Unit tests for log cleaning, secret masking, and event normalization."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.backend.logger.app.sanitizer import (
    MASKED_VALUE,
    MAX_SANITIZE_DEPTH,
    is_sensitive_key,
    normalize_raw_event,
    sanitize_mongo_key,
    sanitize_string_value,
    sanitize_value,
)


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "Password",
        "PASSWORD",
        "token",
        "access_token",
        "ACCESS_TOKEN",
        "refresh_token",
        "authorization",
        "Authorization",
        "secret",
        "client_secret",
        "dek",
        "kek",
        "wrapped_dek",
        "Wrapped_DEK",
        "pepper",
        "jwt",
        "x-internal-service-token",
        "api_key",
        "private_key",
        "master_key",
        "set-cookie",
        "credentials",
        "accessToken",
        "wrappedDek",
        "userPassword",
    ],
)
def test_is_sensitive_key_positive(key: str) -> None:
    """Secret field names are detected across casing, snake_case, and camelCase."""
    assert is_sensitive_key(key) is True


@pytest.mark.parametrize(
    "key",
    [
        "username",
        "deck",
        "starter_deck",
        "deck_size",
        "card_id",
        "duel_id",
        "stage_id",
        "event_id",
        "user_id",
        "request_id",
        "faction",
        "outcome",
    ],
)
def test_is_sensitive_key_no_false_positives_on_benign_keys(key: str) -> None:
    """Normal game fields such as 'deck' must not be confused with 'dek'."""
    assert is_sensitive_key(key) is False


def test_sanitize_value_recursive_dicts_lists_and_tuples() -> None:
    """Secrets are masked inside nested dicts, lists, and tuples while safe fields stay intact."""
    # Build a mixed payload combining game fields, crypto keys, and secrets inside lists/tuples.
    payload = {
        "username": "ash",
        "deck": ["pikachu", "hitler"],
        "card_id": "pinochet",
        "duel_id": "duel-42",
        "password": "super-secret-password",
        "Access_Token": "tok-123",
        "nested": {
            "Authorization": "Bearer secret-jwt",
            "crypto": {
                "DEK": "raw-dek-bytes",
                "kek": "raw-kek-bytes",
                "wrapped_dek": "wrapped-bytes",
                "pepper": "server-pepper",
            },
            "items": [
                {"secret": "s1", "duel_id": "d-1"},
                ("benign", {"Password": "p2"}),
            ],
        },
    }

    sanitized = sanitize_value(payload)

    # Top-level game fields stay readable while password and Access_Token are replaced with '***'.
    assert sanitized["username"] == "ash"
    assert sanitized["deck"] == ["pikachu", "hitler"]
    assert sanitized["card_id"] == "pinochet"
    assert sanitized["duel_id"] == "duel-42"
    assert sanitized["password"] == MASKED_VALUE
    assert sanitized["Access_Token"] == MASKED_VALUE

    # Check deep encryption fields and mixed list/tuple items.
    nested = sanitized["nested"]
    assert nested["Authorization"] == MASKED_VALUE
    assert nested["crypto"] == {
        "DEK": MASKED_VALUE,
        "kek": MASKED_VALUE,
        "wrapped_dek": MASKED_VALUE,
        "pepper": MASKED_VALUE,
    }
    assert nested["items"][0] == {"secret": MASKED_VALUE, "duel_id": "d-1"}
    # Tuples become lists, and nested dicts inside them are still masked.
    tuple_item = list(nested["items"][1])
    assert tuple_item[0] == "benign"
    assert tuple_item[1] == {"Password": MASKED_VALUE}


def test_sanitize_string_value_redacts_bearer_and_raw_jwt() -> None:
    """Bearer headers and JWT strings inside plain messages are replaced with '***'."""
    raw_jwt = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c2VyLTEifQ.sig_part_123"

    # Mixed-case Bearer credentials must be scrubbed from free-form messages.
    bearer_out = sanitize_string_value("Header Authorization: Bearer super-secret-value")
    assert "super-secret-value" not in bearer_out
    assert f"Bearer {MASKED_VALUE}" in bearer_out

    lower_bearer_out = sanitize_string_value("bearer another_tok_456")
    assert "another_tok_456" not in lower_bearer_out
    assert MASKED_VALUE in lower_bearer_out

    # Standalone JWTs (even without "Bearer ") must also be masked.
    jwt_out = sanitize_string_value(f"Rejected jwt={raw_jwt} for user")
    assert raw_jwt not in jwt_out
    assert MASKED_VALUE in jwt_out

    # Ordinary log messages without tokens must stay unchanged.
    benign_out = sanitize_string_value("Duel duel-1 started on stage_1")
    assert benign_out == "Duel duel-1 started on stage_1"


def test_sanitize_mongo_key_and_nested_operator_keys() -> None:
    """Leading '$' and '.' in keys are rewritten so MongoDB treats them as plain text."""
    # Direct helper checks for leading '$' and dotted paths.
    gt_sanitized = sanitize_mongo_key("$gt")
    assert not gt_sanitized.startswith("$")
    assert "gt" in gt_sanitized

    dot_sanitized = sanitize_mongo_key("user.profile.email")
    assert "." not in dot_sanitized
    assert dot_sanitized == "user_profile_email"

    combined = sanitize_mongo_key("$where.password")
    assert not combined.startswith("$")
    assert "." not in combined

    # Inside sanitize_value, key cleaning and secret masking must both apply together.
    payload = {
        "$ne": "admin",
        "user.email": "mario@example.com",
        "user.password": "hunter2",
        "$secret": "top-secret",
    }
    sanitized = sanitize_value(payload)
    for key in sanitized:
        assert not key.startswith("$")
        assert "." not in key
    assert sanitized["user_email"] == "mario@example.com"
    assert sanitized["user_password"] == MASKED_VALUE


def test_sanitize_value_truncates_at_max_depth() -> None:
    """Very deep nested objects stop at MAX_SANITIZE_DEPTH and return '[TRUNCATED]'."""
    # Build a dict nested 5 levels deeper than the allowed MAX_SANITIZE_DEPTH.
    deep: dict[str, object] = {"leaf": "value"}
    for idx in range(MAX_SANITIZE_DEPTH + 5):
        deep = {f"level_{idx}": deep}

    sanitized = sanitize_value(deep)

    # Walk down the cleaned dicts to verify recursion stops cleanly at MAX_SANITIZE_DEPTH.
    cursor: object = sanitized
    depth_reached = 0
    while isinstance(cursor, dict):
        assert len(cursor) == 1
        cursor = next(iter(cursor.values()))
        depth_reached += 1

    assert depth_reached == MAX_SANITIZE_DEPTH
    assert cursor == "[TRUNCATED]"


def test_normalize_raw_event_valid_and_spoofed_service_overridden() -> None:
    """Valid events are cleaned and a fake 'service' field in the payload is ignored."""
    raw_jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ1MSJ9.abc123"
    ingested_at = datetime(2026, 12, 4, 12, 30, 0, tzinfo=timezone.utc)
    raw_event = {
        "service": "login",  # Spoofed service name must be ignored
        "event_id": 42,
        "timestamp": "2026-12-04T12:00:00Z",
        "event_type": "AUTH_CHECK",
        "level": "warn",
        "user_id": "user-123",
        "request_id": "req-abc",
        "message": f"Failed check with Bearer tok-999 and {raw_jwt}",
        "metadata": {
            "duel_id": "d-1",
            "password": "secret-password",
            "$gt": 10,
        },
        "extra_deck": "DX",
        "wrapped_dek": "cipher-dek",
    }

    normalized = normalize_raw_event("gateway", raw_event, ingested_at=ingested_at)
    assert normalized is not None
    # Service always comes from the polled target ("gateway"), not from raw_event.
    assert normalized.service == "gateway"
    assert normalized.event_id == 42
    assert normalized.timestamp == datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
    assert normalized.event_type == "AUTH_CHECK"
    assert normalized.level == "WARN"
    assert normalized.user_id == "user-123"
    assert normalized.request_id == "req-abc"
    assert normalized.ingested_at == ingested_at

    # Check that Bearer token and raw JWT were scrubbed from the log message.
    assert normalized.message is not None
    assert "tok-999" not in normalized.message
    assert raw_jwt not in normalized.message
    assert MASKED_VALUE in normalized.message

    # Unknown extra fields move into metadata, secrets get masked, and "service" is dropped.
    assert normalized.metadata["duel_id"] == "d-1"
    assert normalized.metadata["password"] == MASKED_VALUE
    assert normalized.metadata["extra_deck"] == "DX"
    assert normalized.metadata["wrapped_dek"] == MASKED_VALUE
    assert all(not k.startswith("$") and "." not in k for k in normalized.metadata)
    assert "service" not in normalized.metadata


def test_normalize_raw_event_naive_timestamp_becomes_utc() -> None:
    """Timestamps without a timezone default to UTC, and missing levels default to INFO."""
    normalized = normalize_raw_event(
        "duels",
        {
            "event_id": 0,
            "timestamp": "2026-12-04T10:15:00",
            "event_type": "DUEL_START",
        },
    )
    assert normalized is not None
    assert normalized.timestamp == datetime(2026, 12, 4, 10, 15, 0, tzinfo=timezone.utc)
    assert normalized.level == "INFO"
    assert normalized.ingested_at.tzinfo is not None


@pytest.mark.parametrize(
    "bad_event",
    [
        "not-a-dict",
        ["list"],
        None,
        {"timestamp": "2026-12-04T12:00:00Z", "event_type": "A"},  # Missing event_id
        {"event_id": 1, "event_type": "A"},  # Missing timestamp
        {"event_id": 1, "timestamp": "2026-12-04T12:00:00Z"},  # Missing event_type
        {"event_id": True, "timestamp": "2026-12-04T12:00:00Z", "event_type": "A"},
        {"event_id": False, "timestamp": "2026-12-04T12:00:00Z", "event_type": "A"},
        {"event_id": -1, "timestamp": "2026-12-04T12:00:00Z", "event_type": "A"},
        {"event_id": "1", "timestamp": "2026-12-04T12:00:00Z", "event_type": "A"},
        {"event_id": 1, "timestamp": "not-iso", "event_type": "A"},
        {"event_id": 1, "timestamp": "2026-12-04T12:00:00Z", "event_type": "   "},
    ],
)
def test_normalize_raw_event_rejects_malformed_inputs(bad_event: object) -> None:
    """Malformed events (including boolean event_id values) return None."""
    assert normalize_raw_event("gateway", bad_event) is None
