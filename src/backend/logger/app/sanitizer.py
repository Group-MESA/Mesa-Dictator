"""Clean log events and hide secret fields before saving to MongoDB.

Masks secret keys (passwords, tokens, encryption keys), hides Bearer/JWT
tokens inside text strings, makes MongoDB keys safe, and ensures each event's
service name comes from the polled target rather than the payload.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from .schemas import LogEvent, ServiceName

MASKED_VALUE = "***"
MAX_SANITIZE_DEPTH = 16

# Word-level matches so similar game words like "deck" are not masked by "dek".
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

# Multi-word secret field names checked after normalizing separators to '_'.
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
    # Insert '_' before uppercase letters so camelCase keys (e.g. accessToken) split into words.
    camel_split = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key)
    lowered = camel_split.lower()
    # Replace dashes, dots, spaces, etc. with '_' for uniform multi-word checks.
    normalized = _NON_ALNUM_RE.sub("_", lowered).strip("_")
    if not normalized:
        return False

    # First check exact multi-word secret names (e.g. "wrapped_dek", "api_key").
    if normalized in _SENSITIVE_MULTIWORD_KEYS:
        return True

    # Also match multi-word names wrapped with prefixes/suffixes (e.g. "user_access_token_v1").
    wrapped_normalized = f"_{normalized}_"
    if any(
        f"_{compound}_" in wrapped_normalized for compound in _SENSITIVE_MULTIWORD_KEYS
    ):
        return True

    # Finally check individual word tokens so "deck" or "card_id" stay unmasked.
    tokens = [tok for tok in _NON_ALNUM_RE.split(lowered) if tok]
    return any(tok in _SENSITIVE_WORDS for tok in tokens)


def sanitize_mongo_key(key: str) -> str:
    """Make a dictionary key safe for MongoDB by removing dots and leading '$'."""
    # Dots create nested paths in MongoDB updates, and leading '$' denotes query operators.
    safe = key.replace(".", "_")
    if safe.startswith("$"):
        return f"_{safe}"
    return safe


def sanitize_string_value(value: str) -> str:
    """Hide Bearer credentials and raw JWT strings found inside plain text."""
    # Redact "Bearer <anything>" first, then catch any standalone 3-part JWT string.
    redacted = _BEARER_RE.sub(f"Bearer {MASKED_VALUE}", value)
    return _JWT_RE.sub(MASKED_VALUE, redacted)


def sanitize_value(value: Any, *, _depth: int = 0) -> Any:
    """Walk dicts, lists, and strings with match/case to mask all secret data."""
    # Stop recursing on deeply nested payloads to avoid excessive CPU or stack usage.
    if _depth >= MAX_SANITIZE_DEPTH:
        return "[TRUNCATED]"

    match value:
        case dict() as mapping:
            sanitized_dict: dict[str, Any] = {}
            for raw_key, raw_val in mapping.items():
                key_str = str(raw_key)
                safe_key = sanitize_mongo_key(key_str)
                # Mask the whole value if the key is sensitive; otherwise inspect inside it.
                if is_sensitive_key(key_str):
                    sanitized_dict[safe_key] = MASKED_VALUE
                else:
                    sanitized_dict[safe_key] = sanitize_value(
                        raw_val, _depth=_depth + 1
                    )
            return sanitized_dict
        case list() | tuple() as seq:
            # Clean every item inside lists or tuples (tuples normalize to JSON arrays/lists).
            return [sanitize_value(item, _depth=_depth + 1) for item in seq]
        case str() as text:
            return sanitize_string_value(text)
        case bool() | int() | float() | None:
            return value
        case _:
            # Convert unknown objects to string and scrub any embedded tokens.
            return sanitize_string_value(str(value))


def _parse_iso_timestamp(raw: str) -> datetime | None:
    """Parse an ISO-8601 date string as UTC, or return None if invalid."""
    text = raw.strip()
    if not text:
        return None
    # Normalize trailing 'Z' so datetime.fromisoformat handles it across all formats.
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    # Treat timestamps without an offset as UTC; convert other offsets to UTC.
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
    # Check required fields with match/case; exclude bool because bool is a subclass of int.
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

    # Ignore any service name claimed in the payload; always trust the polled target.
    rest.pop("service", None)

    # Pull standard optional fields out of `rest` so only extra fields remain afterward.
    level = _normalize_level(rest.pop("level", None))
    user_id = _normalize_optional_str(rest.pop("user_id", None))
    request_id = _normalize_optional_str(rest.pop("request_id", None))
    message = _normalize_optional_str(rest.pop("message", None), sanitize=True)

    # Clean the metadata dict; wrap non-dict metadata values so we do not lose context.
    raw_metadata = rest.pop("metadata", None)
    match raw_metadata:
        case dict() as meta_dict:
            metadata: dict[str, Any] = sanitize_value(meta_dict)
        case None:
            metadata = {}
        case other:
            metadata = {"raw_metadata": sanitize_value(other)}

    # Move any unknown top-level fields into metadata after making keys safe and masking secrets.
    for extra_key, extra_val in rest.items():
        key_str = str(extra_key)
        safe_key = sanitize_mongo_key(key_str)
        if is_sensitive_key(key_str):
            metadata[safe_key] = MASKED_VALUE
        else:
            metadata[safe_key] = sanitize_value(extra_val)

    # Normalize ingested_at to UTC so all stored timestamps share the same timezone.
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
