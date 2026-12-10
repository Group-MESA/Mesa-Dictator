"""In-memory async ring buffer for Gateway audit events pulled by logger (:8005).

Fully aligned with the `logger` service contract (`src/backend/logger/app/poller.py`,
`sanitizer.py`, and `schemas.py`):
- Exposes `{service, next_cursor, events}` on `GET /internal/logs`.
- Emits events with `{event_id, timestamp, service, level, event_type, user_id, request_id, message, metadata}`.
- Uses word-boundary sensitive key matching (so game keys like `deck` are preserved while `dek` is masked),
  Bearer/JWT string scrubbing, and MongoDB-safe key normalization via Python 3.12 `match ... case`.
"""

from __future__ import annotations

import asyncio
import re
from collections import deque
from datetime import UTC, datetime
from typing import Any

SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "token",
        "access_token",
        "refresh_token",
        "authorization",
        "secret",
        "dek",
        "kek",
        "wrapped_dek",
        "pepper",
        "jwt",
        "credential",
        "credentials",
        "cookie",
        "apikey",
        "api_key",
        "private_key",
        "master_key",
        "set_cookie",
        "internal_token",
        "x-internal-service-token",
        "x_internal_service_token",
    }
)

_SENSITIVE_MULTIWORD_KEYS: frozenset[str] = frozenset(
    {
        "private_key",
        "master_key",
        "wrapped_dek",
        "access_token",
        "refresh_token",
        "api_key",
        "set_cookie",
        "internal_token",
        "x_internal_service_token",
    }
)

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

REDACTED_VALUE = "***"
MAX_SANITIZE_DEPTH = 16

_CAMEL_BOUNDARY_RE = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+\S+")
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def _is_sensitive_key(key: str) -> bool:
    """Match sensitive key names on word boundaries (avoiding false positives like `deck`)."""
    camel_split = _CAMEL_BOUNDARY_RE.sub(r"\1_\2", key)
    lowered = camel_split.lower()
    normalized = _NON_ALNUM_RE.sub("_", lowered).strip("_")
    if not normalized:
        return False
    if normalized in _SENSITIVE_MULTIWORD_KEYS:
        return True
    wrapped_normalized = f"_{normalized}_"
    if any(
        f"_{compound}_" in wrapped_normalized for compound in _SENSITIVE_MULTIWORD_KEYS
    ):
        return True
    tokens = [tok for tok in _NON_ALNUM_RE.split(lowered) if tok]
    return any(tok in _SENSITIVE_WORDS for tok in tokens)


def _sanitize_mongo_key(key: str) -> str:
    """Ensure metadata keys are safe for downstream MongoDB persistence in `logger`."""
    safe = key.replace(".", "_")
    if safe.startswith("$"):
        return f"_{safe}"
    return safe


def _sanitize_string(value: str) -> str:
    redacted = _BEARER_RE.sub(f"Bearer {REDACTED_VALUE}", value)
    return _JWT_RE.sub(REDACTED_VALUE, redacted)


def sanitize_log_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively mask sensitive keys and Bearer/JWT tokens using Python 3.12 match/case."""
    if _depth >= MAX_SANITIZE_DEPTH:
        return "[TRUNCATED]"

    match value:
        case dict() as mapping:
            sanitized: dict[str, Any] = {}
            for raw_key, raw_val in mapping.items():
                key_str = str(raw_key)
                safe_key = _sanitize_mongo_key(key_str)
                if _is_sensitive_key(key_str):
                    sanitized[safe_key] = REDACTED_VALUE
                else:
                    sanitized[safe_key] = sanitize_log_data(raw_val, _depth=_depth + 1)
            return sanitized
        case list() | tuple() as seq:
            return [sanitize_log_data(item, _depth=_depth + 1) for item in seq]
        case str() as text:
            return _sanitize_string(text)
        case bool() | int() | float() | None:
            return value
        case _:
            return _sanitize_string(str(value))


class AuditLogBuffer:
    """Bounded async-safe ring buffer exposed on GET /internal/logs for logger pull."""

    def __init__(self, *, maxlen: int = 1000, service_name: str = "gateway") -> None:
        if maxlen <= 0:
            raise ValueError("maxlen must be greater than 0.")
        self.service_name = service_name
        self._buffer: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self._lock = asyncio.Lock()
        self._seq: int = 0

    def record_sync(
        self,
        event_type: str,
        *,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Synchronously sanitize and append an audit event matching logger's LogEvent schema."""
        self._seq += 1
        sanitized_meta = sanitize_log_data(metadata) if metadata is not None else {}
        safe_metadata = (
            sanitized_meta
            if isinstance(sanitized_meta, dict)
            else {"raw_metadata": sanitized_meta}
        )
        safe_user_id = (
            _sanitize_string(user_id.strip()) if user_id and user_id.strip() else None
        )
        safe_request_id = (
            _sanitize_string(request_id.strip())
            if request_id and request_id.strip()
            else None
        )
        safe_message = (
            _sanitize_string(message.strip()) if message and message.strip() else None
        )

        event: dict[str, Any] = {
            "event_id": self._seq,
            "timestamp": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "service": self.service_name,
            "level": level.strip().upper() if level and level.strip() else "INFO",
            "event_type": event_type.strip(),
            "user_id": safe_user_id,
            "request_id": safe_request_id,
            "message": safe_message,
            "metadata": safe_metadata,
        }
        self._buffer.append(event)
        return event

    async def record(
        self,
        event_type: str,
        *,
        level: str = "INFO",
        user_id: str | None = None,
        request_id: str | None = None,
        message: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Acquire the async lock, sanitize, and append an audit event."""
        async with self._lock:
            return self.record_sync(
                event_type,
                level=level,
                user_id=user_id,
                request_id=request_id,
                message=message,
                metadata=metadata,
            )

    async def get_since(self, since_id: int = 0, limit: int = 200) -> dict[str, Any]:
        """Return buffered audit events with event_id > since_id up to limit."""
        effective_since = max(0, since_id)
        effective_limit = max(1, min(limit, 500))

        async with self._lock:
            matching = [
                event for event in self._buffer if event["event_id"] > effective_since
            ]
            selected = matching[:effective_limit]
            next_cursor = selected[-1]["event_id"] if selected else effective_since

        return {
            "service": self.service_name,
            "next_cursor": next_cursor,
            "events": selected,
        }
