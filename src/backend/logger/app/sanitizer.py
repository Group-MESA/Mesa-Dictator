"""Recursive secret sanitization and event normalization before MongoDB storage."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from .schemas import LogEvent, ServiceName

MASKED_VALUE = "***"
MAX_SANITIZE_DEPTH = 16

# Matched as whole words so game terms like "deck" are not masked by Data Encryption Key ("dek"), Key Encryption Key ("kek"), or JSON Web Token ("jwt").
_SENSITIVE_WORDS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "token",
        "authorization",
        "secret",
        "dek",
        "kek",
        "pepper",
        "jwt",
        "credential",
        "credentials",
        "cookie",
        "apikey",
    }
)

# Compound secret names checked after normalizing separators to '_'.
_SENSITIVE_MULTIWORD_KEYS: frozenset[str] = frozenset(
    {
        "private_key",
        "master_key",
        "wrapped_dek",
        "access_token",
        "refresh_token",
        "api_key",
        "set_cookie",
        "x_internal_service_token",
    }
)

_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+\S+")
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def is_sensitive_key(key: str) -> bool:
    """Return True if a field name looks like a password, token, or secret key."""
    # Split camelCase and normalize separators to '_'.
    camel_split = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key)
    lowered = camel_split.lower()
    normalized = _NON_ALNUM_RE.sub("_", lowered).strip("_")
    if not normalized:
        return False

    if normalized in _SENSITIVE_MULTIWORD_KEYS:
        return True

    # Match compound names with prefixes or suffixes (e.g. user_access_token_v1).
    wrapped_normalized = f"_{normalized}_"
    if any(
        f"_{compound}_" in wrapped_normalized for compound in _SENSITIVE_MULTIWORD_KEYS
    ):
        return True

    tokens = [tok for tok in _NON_ALNUM_RE.split(lowered) if tok]
    return any(tok in _SENSITIVE_WORDS for tok in tokens)


def sanitize_mongo_key(key: str) -> str:
    """Make a dictionary key safe for MongoDB by removing dots and leading '$'."""
    # MongoDB treats dots as nested paths and leading '$' as operators.
    safe = key.replace(".", "_")
    if safe.startswith("$"):
        return f"_{safe}"
    return safe


def sanitize_string_value(value: str) -> str:
    """Hide Bearer credentials and raw JSON Web Token (JWT) strings found inside plain text."""
    redacted = _BEARER_RE.sub(f"Bearer {MASKED_VALUE}", value)
    return _JWT_RE.sub(MASKED_VALUE, redacted)


def sanitize_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively sanitize dictionaries, lists, and strings to redact secrets."""
    # Guard against deeply nested payloads.
    if _depth >= MAX_SANITIZE_DEPTH:
        return "[TRUNCATED]"

    match value:
        case dict() as mapping:
            sanitized_dict: dict[str, Any] = {}
            for raw_key, raw_val in mapping.items():
                key_str = str(raw_key)
                safe_key = sanitize_mongo_key(key_str)
                if is_sensitive_key(key_str):
                    sanitized_dict[safe_key] = MASKED_VALUE
                else:
                    sanitized_dict[safe_key] = sanitize_value(
                        raw_val, _depth=_depth + 1
                    )
            return sanitized_dict
        case list() | tuple() as seq:
            return [sanitize_value(item, _depth=_depth + 1) for item in seq]
        case str() as text:
            return sanitize_string_value(text)
        case bool() | int() | float() | None:
            return value
        case _:
            return sanitize_string_value(str(value))


def _parse_iso_timestamp(raw: str) -> datetime | None:
    """Parse an International Organization for Standardization 8601 (ISO-8601) timestamp string in Coordinated Universal Time (UTC), or return None if invalid."""
    text = raw.strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _normalize_optional_str(raw: Any, *, sanitize: bool = False) -> str | None:
    """Clean an optional string field and optionally redact embedded tokens."""
    match raw:
        case None:
            return None
        case str() as text:
            stripped = text.strip()
            if not stripped:
                return None
            return sanitize_string_value(stripped) if sanitize else stripped
        case _:
            return None


def _normalize_level(raw: Any) -> str:
    """Normalize log level to uppercase, defaulting to INFO."""
    match raw:
        case str() as text if text.strip():
            return text.strip().upper()
        case _:
            return "INFO"


def normalize_raw_event(
    service: ServiceName,
    raw_event: Any,
    *,
    ingested_at: datetime | None = None,
) -> LogEvent | None:
    """Validate and clean one raw event into a LogEvent, or return None if malformed."""
    # Validate required fields (exclude booleans since bool subclasses int in Python).
    match raw_event:
        case {
            "event_id": int(event_id),
            "event_type": str(raw_event_type),
            "timestamp": str(raw_timestamp),
            **rest,
        } if not isinstance(event_id, bool) and event_id >= 0:
            event_type = raw_event_type.strip()
            if not event_type:
                return None
            parsed_ts = _parse_iso_timestamp(raw_timestamp)
            if parsed_ts is None:
                return None
        case _:
            return None

    # Always trust the polled target name rather than the payload's service field.
    rest.pop("service", None)

    level = _normalize_level(rest.pop("level", None))
    user_id = _normalize_optional_str(rest.pop("user_id", None))
    request_id = _normalize_optional_str(rest.pop("request_id", None))
    message = _normalize_optional_str(rest.pop("message", None), sanitize=True)

    # Sanitize metadata, wrapping non-dictionary values so context is not lost.
    raw_metadata = rest.pop("metadata", None)
    match raw_metadata:
        case dict() as meta_dict:
            metadata: dict[str, Any] = sanitize_value(meta_dict)
        case None:
            metadata = {}
        case other:
            metadata = {"raw_metadata": sanitize_value(other)}

    # Move any remaining top-level fields into metadata after sanitization.
    for extra_key, extra_val in rest.items():
        key_str = str(extra_key)
        safe_key = sanitize_mongo_key(key_str)
        if is_sensitive_key(key_str):
            metadata[safe_key] = MASKED_VALUE
        else:
            metadata[safe_key] = sanitize_value(extra_val)

    if ingested_at is None:
        ingested_ts = datetime.now(UTC)
    elif ingested_at.tzinfo is None:
        ingested_ts = ingested_at.replace(tzinfo=UTC)
    else:
        ingested_ts = ingested_at.astimezone(UTC)

    try:
        return LogEvent(
            service=service,
            event_id=event_id,
            timestamp=parsed_ts,
            event_type=event_type,
            level=level,
            user_id=user_id,
            request_id=request_id,
            message=message,
            metadata=metadata,
            ingested_at=ingested_ts,
        )
    except ValidationError:
        return None
