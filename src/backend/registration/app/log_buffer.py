"""In-memory audit log buffer with sensitive-key sanitization, polled by the logger service."""

from __future__ import annotations

import copy
import re
import threading
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from .config import DEFAULT_LOG_BUFFER_MAXLEN

EVENT_USER_REGISTERED = "USER_REGISTERED"
EVENT_REGISTER_CONFLICT = "REGISTER_CONFLICT"
EVENT_VERIFY_SUCCESS = "VERIFY_SUCCESS"
EVENT_VERIFY_FAILED = "VERIFY_FAILED"
EVENT_BF_SNAPSHOT_SERVED = "BF_SNAPSHOT_SERVED"
EVENT_INTERNAL_AUTH_REJECTED = "INTERNAL_AUTH_REJECTED"

MAX_METADATA_DEPTH = 8
MAX_LOG_LIMIT = 500
DEFAULT_LOG_LIMIT = 200

_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")

_FORBIDDEN_WORDS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "email",
        "dek",
        "kek",
        "pepper",
        "token",
        "authorization",
        "secret",
        "credential",
        "credentials",
        "jwt",
        "apikey",
    }
)

_FORBIDDEN_COMPOUNDS: frozenset[str] = frozenset(
    {
        "user_dek",
        "wrapped_dek",
        "kdf_salt",
        "password_pepper",
        "password_hash",
        "access_token",
        "refresh_token",
        "internal_service_token",
        "x_internal_service_token",
        "api_key",
        "private_key",
        "master_key",
    }
)


def _is_forbidden_key(key: str) -> bool:
    """Return True if a metadata key looks like Personally Identifiable Information (PII), a credential, or a cryptographic secret."""
    camel_split = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key)
    lowered = camel_split.lower()
    normalized = _NON_ALNUM_RE.sub("_", lowered).strip("_")
    if not normalized:
        return False

    if normalized in _FORBIDDEN_COMPOUNDS:
        return True

    wrapped = f"_{normalized}_"
    if any(f"_{compound}_" in wrapped for compound in _FORBIDDEN_COMPOUNDS):
        return True

    tokens = [tok for tok in _NON_ALNUM_RE.split(lowered) if tok]
    return any(tok in _FORBIDDEN_WORDS for tok in tokens)


def _sanitize_value(value: Any, *, _depth: int = 0) -> Any:
    """Recursively copy metadata values while stripping forbidden keys and capping nesting depth."""
    if _depth >= MAX_METADATA_DEPTH:
        return "[TRUNCATED]"

    match value:
        case Mapping() as mapping:
            cleaned: dict[str, Any] = {}
            for raw_key, raw_val in mapping.items():
                key_str = str(raw_key)
                if _is_forbidden_key(key_str):
                    continue
                cleaned[key_str] = _sanitize_value(raw_val, _depth=_depth + 1)
            return cleaned
        case list() | tuple() as sequence:
            return [_sanitize_value(item, _depth=_depth + 1) for item in sequence]
        case bool() | int() | float() | str() | None:
            return value
        case _:
            return str(value)


def _sanitize_metadata(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate, sanitize, and copy an audit metadata mapping for safe logging."""
    match metadata:
        case None:
            return {}
        case Mapping() as mapping:
            result = _sanitize_value(mapping, _depth=0)
            return result if isinstance(result, dict) else {}
        case _:
            raise TypeError("metadata must be a mapping or None.")


class AuditLogBuffer:
    """Thread-safe ring buffer for audit events with cursor pagination."""

    def __init__(
        self,
        max_events: int = DEFAULT_LOG_BUFFER_MAXLEN,
        *,
        service_name: str = "registration",
    ) -> None:
        """Initialize a bounded audit log buffer for the given service name."""
        if isinstance(max_events, bool) or max_events < 1:
            raise ValueError("max_events must be an integer >= 1.")
        clean_service = service_name.strip()
        if not clean_service:
            raise ValueError("service_name cannot be empty.")

        self._service_name = clean_service
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._last_id = 0
        self._lock = threading.Lock()

    def record(
        self,
        *,
        event_type: str,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        message: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a sanitized audit event with a Coordinated Universal Time (UTC) timestamp and return a copy."""
        clean_event_type = event_type.strip()
        if not clean_event_type:
            raise ValueError("event_type cannot be empty.")

        clean_level = level.strip().upper() or "INFO"
        safe_metadata = _sanitize_metadata(metadata)
        timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")

        with self._lock:
            self._last_id += 1
            event: dict[str, Any] = {
                "event_id": self._last_id,
                "service": self._service_name,
                "event_type": clean_event_type,
                "timestamp": timestamp,
                "level": clean_level,
                "user_id": user_id,
                "request_id": request_id,
                "message": message,
                "metadata": safe_metadata,
            }
            self._events.append(event)
            return copy.deepcopy(event)

    def read_since(
        self,
        *,
        since_id: int = 0,
        limit: int = DEFAULT_LOG_LIMIT,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Return a (next_cursor, events) pair for audit events strictly newer than since_id."""
        if isinstance(since_id, bool) or since_id < 0:
            raise ValueError("since_id must be a non-negative integer.")
        if isinstance(limit, bool) or limit < 1 or limit > MAX_LOG_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_LOG_LIMIT}.")

        with self._lock:
            matched = [
                copy.deepcopy(ev) for ev in self._events if ev["event_id"] > since_id
            ]
            batch = matched[:limit]
            if batch:
                next_cursor = batch[-1]["event_id"]
            else:
                next_cursor = max(since_id, self._last_id)
            return next_cursor, batch

    def get_logs_payload(
        self,
        *,
        since_id: int = 0,
        limit: int = DEFAULT_LOG_LIMIT,
    ) -> dict[str, Any]:
        """Build the response dictionary served by GET /internal/logs."""
        next_cursor, events = self.read_since(since_id=since_id, limit=limit)
        return {
            "next_cursor": next_cursor,
            "events": events,
        }
